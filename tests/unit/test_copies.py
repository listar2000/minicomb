"""How a turn ends in a sandbox of its own, beyond the rules that hold for every history."""

import asyncio
from contextlib import suppress
from pathlib import Path

import pytest

from minicomb.engine.copies import Copies
from minicomb.engine.history import ViewSpec, new_id
from minicomb.engine.plain import PlainCommits
from minicomb.engine.secrets import Secrets
from minicomb.errors import SandboxEnded, TransientError
from minicomb.protocols import SandboxSpec
from tests.support.fakes import FakeSandbox


class Slow(FakeSandbox):
    """A command needs a while until it starts, as on its way to a real sandbox."""

    delay_s = 0.0
    is_gone = False

    async def exec(self, command, **options):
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


@pytest.fixture
async def opened(tmp_path):
    """A history, a view of its empty first commit, the sandbox of that view, and whether that was lost."""
    lost = asyncio.Event()
    provider = Provider(tmp_path / "sandbox")
    history = Copies(
        folder=tmp_path / "record",
        provider=provider,
        spec=lambda name: SandboxSpec(),
        secrets=Secrets([]),
        repeat=once,
        saved=None,
        on_machine=lambda id, runs: None,
        on_saved=lambda save, commits: None,
        on_lost=lost.set,
    )
    view = await history.open(await history.begin(None, new_id()), ViewSpec(writes=None))
    yield history, view, provider.sandbox, lost
    await history.close()


async def test_a_command_that_still_runs_ends_with_its_turn(opened):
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


@pytest.mark.parametrize("end", ["commit", "move"])
async def test_a_command_on_its_way_does_not_start_after_its_turn(opened, end):
    _, view, sandbox, lost = opened
    first = (await view.commit(new_id())).commit
    await view.exec("true")
    sandbox.delay_s = 0.3
    running = asyncio.create_task(view.exec("while sleep 0.01; do echo >> late; done"))
    await asyncio.sleep(0.01)

    await (view.commit(new_id()) if end == "commit" else view.move(first))

    assert running.done()
    await asyncio.gather(running, return_exceptions=True)
    sandbox.delay_s = 0
    count = "cat late 2> /dev/null | wc -l"
    before = (await view.exec(count)).stdout
    await asyncio.sleep(0.2)
    assert (await view.exec(count)).stdout == before and not lost.is_set()


async def test_a_sandbox_that_ends_with_a_turn_is_lost(opened):
    history, view, sandbox, lost = opened
    await view.exec("echo 1 > a")
    sandbox.is_gone = True
    commit = asyncio.create_task(view.commit(new_id()))
    await lost.wait()
    assert not commit.done(), "it waits until the history is closed"
    await history.close()
    with pytest.raises(asyncio.CancelledError):
        await commit


async def test_what_a_run_did_not_finish_is_removed_when_it_goes_on(tmp_path):
    first = await PlainCommits(tmp_path / "record", Secrets([])).begin(None, new_id())
    (tmp_path / "record/.unfinished/files").mkdir(parents=True)
    commits = PlainCommits(tmp_path / "record", Secrets([]))
    assert [path.name for path in (tmp_path / "record").iterdir()] == commits.commits() == [first]
