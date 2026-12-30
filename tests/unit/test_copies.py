"""How a reply ends in a sandbox of its own, beyond the rules that hold for every history."""

import asyncio
from contextlib import suppress
from pathlib import Path
from unittest.mock import Mock

import pytest

from minicomb.engine.copies import Copies
from minicomb.engine.history import ViewSpec
from minicomb.engine.home import History
from minicomb.engine.secrets import Secrets
from minicomb.engine.trees import new_id
from minicomb.errors import SandboxEnded, TransientError
from minicomb.protocols import ExecResult, SandboxSpec
from tests.support.fakes import FakeSandbox

HANGS = "a command that hangs"
LATE = "while sleep 0.01; do echo >> late; done"


class Slow(FakeSandbox):
    """A command needs a while until it starts, as on its way to a real sandbox."""

    delay_s = 0.0
    is_gone = False

    async def exec(self, command, **options):
        if command == HANGS:  # As in a container, only the command itself ends.
            await asyncio.sleep(options["timeout_s"] or 60)
            return ExecResult(124, "", "")
        await asyncio.sleep(self.delay_s)
        return await super().exec(command, **options)

    async def restart(self):
        if self.is_gone:
            raise SandboxEnded("the sandbox has ended")
        await super().restart()


class Provider:
    mounts = saves = False

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    async def create(self, spec: SandboxSpec) -> Slow:
        self.folder.mkdir()
        self.sandbox = Slow(spec, self.folder)
        return self.sandbox

    async def stop(self, id: str) -> None: ...

    async def forget(self, saved: str) -> None: ...


async def once(operation):
    return await operation()


async def goes_on(view) -> bool:
    """Whether something in the view still writes."""
    sizes = await view.exec("touch late; wc -c < late; sleep 0.2; wc -c < late")
    return len({*sizes.stdout.split()}) == 2


@pytest.fixture
async def opened(tmp_path):
    """A history, a view of its empty first commit, the sandbox of that view, and whether that was lost."""
    lost = asyncio.Event()
    provider = Provider(tmp_path / "sandbox")
    history = History(
        Copies,
        folder=tmp_path / "record",
        provider=provider,
        spec=lambda name: SandboxSpec(),
        secrets=Secrets([]),
        repeat=once,
        saved=None,
        on_machine=lambda id, runs: None,
        on_saved=lambda *_: None,
        on_lost=lambda _: lost.set(),
    )
    view = await history.open(await history.begin(None, new_id()), ViewSpec(writes=None))
    yield history, view, provider.sandbox, lost
    await history.close()


async def test_a_sandbox_that_cannot_be_noted_is_stopped(opened, tmp_path, monkeypatch):
    """F9. Such as with a full disk here. Nobody would know of it."""
    history, _, first, _ = opened
    history.views._provider.folder = tmp_path / "another"
    with monkeypatch.context() as patch, pytest.raises(OSError, match="the disk is full"):
        patch.setattr(history.views, "_on_machine", Mock(side_effect=OSError("the disk is full")))
        await history.open(await history.begin(None, new_id()), ViewSpec())
    another = history.views._provider.sandbox
    assert another is not first and another.stopped


async def test_a_command_that_still_runs_ends_with_its_reply(opened):
    history, view, _, lost = opened
    started = asyncio.Event()
    running = asyncio.create_task(
        view.exec("echo 1 > a; echo; sleep 60; echo 2 > a", on_output=lambda _: started.set())
    )
    await started.wait()

    done = await view.commit(new_id())

    with suppress(TransientError):
        assert (await running).exit_code
    assert await history.read(done.commit, "a") == b"1\n"
    assert (await view.exec("cat a")).stdout == "1\n" and not lost.is_set(), "the sandbox is still there"


async def test_a_command_on_its_way_does_not_start_after_its_reply(opened):
    _, view, sandbox, lost = opened
    await view.exec("true")
    sandbox.delay_s = 0.3
    running = asyncio.create_task(view.exec(LATE))
    await asyncio.sleep(0.01)

    await view.commit(new_id())

    assert running.done()
    await asyncio.gather(running, return_exceptions=True)
    sandbox.delay_s = 0
    assert not await goes_on(view) and not lost.is_set()


@pytest.mark.parametrize("how", ["too long", "cancelled"])
async def test_a_command_that_is_cut_off_ends_all_of_its_reply(opened, how):
    _, view, _, lost = opened
    await view.exec(f"echo 1 > a; ({LATE}) > /dev/null 2>&1 &")
    await view.exec("exit 124", timeout_s=5)
    assert await goes_on(view), "a command that ends with 124 by itself was not cut off"

    if how == "too long":
        assert (await view.exec(HANGS, timeout_s=0.1)).exit_code == 124
    else:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(view.exec(HANGS), 0.1)

    assert not await goes_on(view) and not lost.is_set()
    assert (await view.exec("cat a")).stdout == "1\n", "the reply goes on with its files"


async def test_a_sandbox_that_ends_with_a_reply_is_lost(opened):
    history, view, sandbox, lost = opened
    await view.exec("echo 1 > a")
    sandbox.is_gone = True
    calls = [asyncio.create_task(view.commit(new_id()))]
    await lost.wait()
    missing = new_id()
    calls += [asyncio.create_task(call) for call in (history.has([missing]), history.files(missing))]
    done, _ = await asyncio.wait(calls, timeout=0.1)
    assert not done, "a result or an error came before the history was closed"
    await history.close()
    for ended in await asyncio.gather(*calls, return_exceptions=True):
        assert isinstance(ended, asyncio.CancelledError)
