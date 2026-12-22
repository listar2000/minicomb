"""What the Sail provider does itself, with processes on this machine in place of a Sail sandbox.

`tests/live/test_sandbox.py` runs it against Sail."""

import asyncio
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sail
from sail.errors import (
    ApiError,
    ImageBuildError,
    InvalidArgumentError,
    PermissionDeniedError,
    SailboxCreationError,
    SailboxExecutionError,
    SailboxHostLostError,
    SailboxTerminatedError,
    TransportError,
)

from minicomb.errors import FileProblem, MinicombError, SettingsError, TransientError
from minicomb.plugins.sandboxes.sail import SailProvider, SailSandbox
from minicomb.protocols import ExecResult, SandboxSpec


def aio(function: Callable[..., Awaitable[Any]]) -> Any:
    """A function as Sail offers it: `name.aio(...)` for async code."""
    return SimpleNamespace(aio=function)


class LocalBox:
    """The part of `sail.Sailbox` that the provider uses. Its commands run on this machine."""

    sailbox_id = "sb_1"

    def __init__(self, piece: int = 65536) -> None:
        self.exec = aio(self._exec)
        self._piece = piece
        """How many bytes of output arrive at once."""

    async def _exec(self, command: list[str], *, cwd: str | None, env: dict[str, str], **_: Any) -> Any:
        pipe = asyncio.subprocess.PIPE
        process = await asyncio.create_subprocess_exec(
            *command, cwd=cwd, env={**os.environ, **env}, stdin=pipe, stdout=pipe, stderr=pipe
        )
        stdin, stdout, stderr = process.stdin, process.stdout, process.stderr
        assert stdin and stdout and stderr

        async def pieces(stream: asyncio.StreamReader) -> AsyncIterator[bytes]:
            while piece := await stream.read(self._piece):
                yield piece

        async def write(data: bytes) -> None:
            stdin.write(data)
            await stdin.drain()

        async def close() -> None:
            stdin.close()

        async def wait() -> Any:
            return SimpleNamespace(exit_code=await process.wait())

        return SimpleNamespace(
            stdin=SimpleNamespace(write=write, close=close),
            stdout_bytes=pieces(stdout),
            stderr_bytes=pieces(stderr),
            wait=wait,
            close=lambda: None,
        )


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


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (SailboxTerminatedError("it is gone"), TransientError),
        (SailboxHostLostError("the machine is lost"), TransientError),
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
