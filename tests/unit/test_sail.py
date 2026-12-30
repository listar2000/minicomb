"""What the Sail provider does itself, with processes on this machine in place of a Sail sandbox.

`tests/live/test_sandbox.py` runs it against Sail."""

import asyncio
import itertools
import os
import signal
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any

import pytest
import sail
from sail.errors import (
    ApiError,
    ImageBuildError,
    InvalidArgumentError,
    NotFoundError,
    PermissionDeniedError,
    SailboxCreationError,
    SailboxExecutionError,
    SailboxHostLostError,
    SailboxTerminatedError,
    TransportError,
)

from minicomb.errors import FileProblem, MinicombError, SandboxEnded, SaveGone, SettingsError, TransientError
from minicomb.plugins.sandboxes.sail import SailProvider, SailSandbox
from minicomb.protocols import ExecResult, SandboxSpec
from tests.support.world import write_files


def aio(function: Callable[..., Awaitable[Any]]) -> Any:
    """A function as Sail offers it: `name.aio(...)` for async code."""
    return SimpleNamespace(aio=function)


class LocalBox:
    """The part of `sail.Sailbox` that the provider uses. Its commands run on this machine."""

    sailbox_id = "sb_1"

    def __init__(self, piece: int = 65536, lost: Callable[[int, int], bool] = lambda *_: False) -> None:
        self.exec = aio(self._exec)
        self.run = aio(self._run)
        self._piece = piece
        """How many bytes of output arrive at once."""
        self._lost = lost
        """Whether a piece gets lost on its way, by the number of the command and that of the piece in its output."""
        self._commands = itertools.count()
        self.started: dict[str, asyncio.subprocess.Process] = {}
        """The commands so far, by their keys."""
        self.killed: list[str] = []
        """The keys of the commands whose control groups were killed."""

    async def _run(self, command: list[str], **_: Any) -> None:
        self.killed.append(command[-1])

    async def _exec(
        self,
        command: list[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] = MappingProxyType({}),
        idempotency_key: str = "",
        **_: Any,
    ) -> Any:
        command_number = next(self._commands)
        pipe = asyncio.subprocess.PIPE
        process = await asyncio.create_subprocess_exec(
            *command, cwd=cwd, env={**os.environ, **env}, stdin=pipe, stdout=pipe, stderr=pipe, start_new_session=True
        )
        if idempotency_key:
            self.started[idempotency_key] = process
        stdin, stdout, stderr = process.stdin, process.stdout, process.stderr
        assert stdin and stdout and stderr

        async def pieces(stream: asyncio.StreamReader) -> AsyncIterator[bytes]:
            for number in itertools.count():
                if not (piece := await stream.read(self._piece)):
                    return
                if not self._lost(command_number, number):
                    yield piece

        async def write(data: bytes) -> None:
            stdin.write(data)
            await stdin.drain()

        async def close() -> None:
            stdin.close()

        async def wait() -> Any:
            return SimpleNamespace(exit_code=await process.wait())

        async def cancel(*, force: bool) -> None:
            os.killpg(process.pid, signal.SIGKILL if force else signal.SIGINT)

        return SimpleNamespace(
            stdin=SimpleNamespace(write=write, close=close),
            stdout_bytes=pieces(stdout),
            stderr_bytes=pieces(stderr),
            wait=wait,
            cancel=cancel,
            close=lambda: None,
        )


@pytest.fixture(autouse=True)
def kept(monkeypatch, tmp_path_factory) -> Path:
    """Where the outputs of commands are kept."""
    kept = tmp_path_factory.mktemp("kept") / "outputs"
    monkeypatch.setattr("minicomb.plugins.sandboxes.sail.KEPT", str(kept))
    return kept


@pytest.fixture(autouse=True)
def status(monkeypatch) -> SimpleNamespace:
    """What Sail says about the sandbox when it is asked."""
    status = SimpleNamespace(status="running", reason=None)

    async def get(_: str) -> Any:
        return status

    monkeypatch.setattr(sail.Sailbox, "get", aio(get))
    return status


def sandbox_on(box: Any) -> SailSandbox:
    return SailSandbox(box, {}, ends_at=time.monotonic() + 60)


# A mark may begin with any digit, which must not become a part of the NUL before it, as in "\012".
@pytest.mark.parametrize("mark", ["12" * 16, "ab" * 16])
@pytest.mark.parametrize("piece", [1, 7, 65536])
async def test_the_output_arrives_whole_and_without_the_mark_at_its_end(piece, mark, monkeypatch):
    monkeypatch.setattr("minicomb.plugins.sandboxes.sail.uuid4", lambda: SimpleNamespace(hex=mark))
    sandbox = sandbox_on(LocalBox(piece))
    result = await sandbox.exec("printf 'a\\0'; cat; printf '\\0b\\0' >&2; exit 37", stdin="\0Größe\n\0")
    assert result == ExecResult(37, "a\0\0Größe\n\0", "\0b\0")


async def test_a_process_in_the_background_neither_delays_the_call_nor_adds_to_its_output():
    started = time.monotonic()
    result = await sandbox_on(LocalBox()).exec("(sleep 0.3; echo late; sleep 3) & seq 3; exit 3")
    assert (result.exit_code, result.stdout) == (3, "1\n2\n3\n")
    assert time.monotonic() - started < 2


async def test_a_command_that_kills_what_waits_for_it_still_has_an_exit_code():
    result = await sandbox_on(LocalBox()).exec("echo early; kill -KILL $PPID")
    assert (result.exit_code, result.stdout) == (-9, "early\n")


async def test_a_sandbox_that_ends_is_not_taken_for_a_command_that_fails(status):
    status.status, status.reason = "terminated", "lifetime_expired"
    with pytest.raises(TransientError, match="lifetime_expired"):
        await sandbox_on(LocalBox()).exec("kill -KILL $PPID")


async def test_a_command_that_takes_too_long_is_killed_and_gives_124():
    box = LocalBox()
    result = await sandbox_on(box).exec("echo early; sleep 60", timeout_s=1)
    assert (result.exit_code, result.stdout) == (124, "early\n")
    await is_killed(box)


async def test_a_command_whose_call_is_cancelled_is_killed():
    box = LocalBox()
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.3):
            await sandbox_on(box).exec("sleep 60")
    await is_killed(box)


async def is_killed(box: LocalBox) -> None:
    """Check that the one command of `box` was killed, and its control group too."""
    ((key, process),) = box.started.items()
    async with asyncio.timeout(5):
        assert await process.wait() == -signal.SIGKILL
    assert box.killed == [key]


@pytest.mark.parametrize(
    "lost",
    [
        lambda command, piece: (command, piece) == (0, 5),
        lambda command, piece: command == 0 and piece % 3 == 1,
        lambda command, piece: command == 0 and piece > 5,
        lambda command, piece: command == 0,
        lambda command, piece: command < 4 and piece > 5,
    ],
    ids=["one piece", "every third", "the end", "everything", "a part of the copy too"],
)
async def test_what_gets_lost_of_an_output_is_read_again(lost, monkeypatch):
    monkeypatch.setattr("minicomb.plugins.sandboxes.sail.PIECE", 100_000)
    arrived: list[str] = []
    command = "seq 1 100000 | tee /dev/stderr; exit 3"
    result = await sandbox_on(LocalBox(4096, lost)).exec(command, on_output=arrived.append)
    whole = "".join(f"{number}\n" for number in range(1, 100001))
    assert result == ExecResult(3, whole, whole)
    assert "".join(arrived) == whole


@pytest.mark.parametrize("lost", [lambda _, piece: piece == 5, lambda _, piece: piece > 5], ids=["a part", "the end"])
async def test_an_output_is_never_returned_in_part(lost, kept):
    kept.write_text("in the way, so that no output is kept")
    with pytest.raises(TransientError, match="lost"):
        await sandbox_on(LocalBox(4096, lost)).exec("seq 1 100000")
    assert (await sandbox_on(LocalBox()).exec("seq 3")).stdout == "1\n2\n3\n"


async def test_an_output_is_kept_only_until_the_next_command(kept):
    box = LocalBox()
    sandbox = sandbox_on(box)
    for _ in range(3):
        await sandbox.exec("echo hello")
    assert {path.name for path in kept.iterdir()} == {
        f"{list(box.started)[-1]}.{name}" for name in ("stdout", "stderr")
    }
    assert kept.stat().st_mode & 0o077 == 0


async def test_a_folder_arrives_whole_or_not_at_all(tmp_path, kept):
    source, target = tmp_path / "source", tmp_path / "target"
    write_files(source, {f"{number}.txt": f"{number}\n" * 999 for number in range(50)})
    write_files(target, {"before.txt": "still here"})

    def lost(command: int, piece: int) -> bool:
        return command == 0 and piece == 5

    kept.write_text("in the way, so that no output is kept")
    with pytest.raises(TransientError, match="lost"):
        await sandbox_on(LocalBox(4096, lost)).download(str(source), target)
    assert [path.name for path in target.iterdir()] == ["before.txt"]

    kept.unlink()
    await sandbox_on(LocalBox(4096, lost)).download(str(source), target)
    assert {path.name: path.read_text() for path in target.iterdir()} == {
        path.name: path.read_text() for path in source.iterdir()
    }


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (SailboxTerminatedError("it is gone"), SandboxEnded),
        (SailboxHostLostError("the machine is lost"), SandboxEnded),
        (SailboxExecutionError("sailbox sb_1 is terminating and cannot be resumed"), SandboxEnded),
        (TransportError("no connection"), TransientError),
        (ApiError("busy", status_code=503, retryable=True), TransientError),
        (SailboxCreationError("too many sandboxes", status_code=429), TransientError),
        (SailboxCreationError("no credits left", status_code=402), MinicombError),
        (PermissionDeniedError("invalid API key"), SettingsError),
    ],
    ids=lambda value: getattr(value, "__name__", str(value)),
)
async def test_an_error_of_sail_says_whether_to_try_again(error, expected, monkeypatch):
    async def fail(*_: Any, **__: Any) -> Any:
        raise error

    monkeypatch.setattr(sail.App, "find", aio(fail))
    with pytest.raises(MinicombError, match=str(error)) as caught:
        await SailProvider().create(SandboxSpec(image="python:3.12"))
    assert type(caught.value) is expected


async def test_only_a_save_to_start_from_may_not_be_gone(monkeypatch):
    gone = NotFoundError("it is gone")

    async def fail(*_: Any, **__: Any) -> Any:
        raise gone

    monkeypatch.setattr(sail.Sailbox, "get", aio(fail))
    monkeypatch.setattr(sail.Sailbox, "from_checkpoint", aio(fail))
    monkeypatch.setattr(sail.SailboxCheckpoint, "get", aio(fail))
    await SailProvider().stop("sb_1")
    await SailProvider().forget("sbcp_1")
    with pytest.raises(SaveGone, match="it is gone"):
        await SailProvider().create(SandboxSpec(image="python:3.12", saved="sbcp_1"))
    gone = ApiError("a checkpoint is no longer available", status_code=409)  # It is just being deleted.
    with pytest.raises(SaveGone, match="no longer available"):
        await SailProvider().create(SandboxSpec(image="python:3.12", saved="sbcp_1"))


MISTAKE = SailboxExecutionError("invalid_argument: unknown instruction: RUNN", rpc_status="invalid_argument")


@pytest.mark.parametrize(
    ("failing", "error", "expected"),
    [
        ("image", ImageBuildError("no such bird"), MinicombError),
        ("image", MISTAKE, MinicombError),
        ("Dockerfile", ImageBuildError("no such bird"), FileProblem),
        ("Dockerfile", MISTAKE, FileProblem),
        ("Dockerfile", InvalidArgumentError("dockerfile text is required"), FileProblem),
        ("Dockerfile", TransportError("no connection"), TransientError),
        ("setup", ImageBuildError("no such bird"), TransientError),
    ],
)
async def test_what_did_not_build_decides_whether_to_try_again(failing, error, expected, monkeypatch, tmp_path: Path):
    async def image(*_: Any, **__: Any) -> Any:
        return first

    async def fail() -> Any:
        raise error

    broken = SimpleNamespace(build=aio(fail))
    first = broken
    if failing == "setup":
        first = SimpleNamespace(build=aio(image), run_commands=lambda *_: broken)
    monkeypatch.setattr(sail.App, "find", aio(image))
    monkeypatch.setattr(type(sail.Image), "from_registry", lambda *_: first)
    monkeypatch.setattr(type(sail.Image), "from_dockerfile", aio(image))
    (tmp_path / "Dockerfile").touch()

    spec = SandboxSpec(image="python:3.12") if failing == "image" else SandboxSpec(build=tmp_path, setup="exit 3")
    with pytest.raises(MinicombError, match=str(error)) as caught:
        await SailProvider().create(spec)
    assert type(caught.value) is expected
