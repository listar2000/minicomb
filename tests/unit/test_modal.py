"""What the Modal provider does itself, with processes on this machine in place of a Modal sandbox.

`tests/live/test_sandbox.py` runs it against Modal."""

import asyncio
import io
import os
import tarfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import modal
import pytest

from minicomb.errors import TransientError
from minicomb.protocols import SandboxSpec
from minicomb.sandboxes.modal import ModalProvider, ModalSandbox

pytestmark = pytest.mark.skipif(not Path("/proc/self/environ").exists(), reason="needs the /proc of Linux")


def aio(function: Callable[..., Awaitable[Any]]) -> Any:
    """A function as Modal offers it: `name.aio(...)` for async code."""
    return SimpleNamespace(aio=function)


class LocalSandbox:
    """The part of `modal.Sandbox` that the provider uses. Its commands run on this machine."""

    def __init__(self, path: str = "", lost: bool = False) -> None:
        self.exec = aio(self._exec)
        self.terminate = aio(self._terminate)
        self.running = True
        self._path = path
        """A folder whose programs hide the machine's own."""
        self._lost = lost
        """Whether the connection breaks after the first output."""

    async def _exec(self, *command: str, workdir: str | None = None, env: Any = None, **_: Any) -> Any:
        pipe = asyncio.subprocess.PIPE
        environment = {**os.environ, "PATH": f"{self._path}:{os.environ['PATH']}", **(env or {})}
        process = await asyncio.create_subprocess_exec(
            *command, cwd=workdir, env=environment, stdin=pipe, stdout=pipe, stderr=pipe
        )
        stdin, stdout, stderr = process.stdin, process.stdout, process.stderr
        assert stdin and stdout and stderr

        async def output() -> AsyncIterator[bytes]:
            while piece := await stdout.read(1):
                yield piece
                if self._lost:
                    raise modal.exception.ServiceError("the connection was lost")

        return SimpleNamespace(
            stdin=SimpleNamespace(write=stdin.write, write_eof=stdin.write_eof, drain=aio(stdin.drain)),
            stdout=output(),
            stderr=SimpleNamespace(read=aio(stderr.read)),
            wait=aio(process.wait),
        )

    async def _terminate(self) -> None:
        self.running = False


def sandbox_on(local: Any) -> ModalSandbox:
    return ModalSandbox(local, ends_at=time.monotonic() + 60)


@pytest.mark.parametrize("ending", ["timeout", "cancelled", "lost connection"])
async def test_a_command_is_killed_with_everything_it_started(ending, tmp_path):
    # `setsid` takes the loop out of the command's process group, as a server that goes into the background does.
    command = "setsid bash -c 'while sleep 0.02; do echo >> ticks; done' & until [ -s ticks ]; do sleep 0.02; done; "
    command += "echo x; sleep 60"
    started = asyncio.Event()
    sandbox = sandbox_on(LocalSandbox(lost=ending == "lost connection"))
    running = asyncio.create_task(
        sandbox.exec(
            command,
            cwd=str(tmp_path),
            timeout_s=0.5 if ending == "timeout" else None,
            on_output=lambda _: started.set(),
        )
    )
    await started.wait()
    if ending == "timeout":
        assert (await running).exit_code == 124
    elif ending == "cancelled":
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    else:
        with pytest.raises(TransientError):
            await running

    ticks = (tmp_path / "ticks").stat().st_size
    await asyncio.sleep(0.2)
    assert (tmp_path / "ticks").stat().st_size == ticks


async def test_a_command_with_a_nul_is_refused_and_not_run_in_part(tmp_path):
    with pytest.raises(ValueError, match="NUL"):
        await sandbox_on(LocalSandbox()).exec("touch first\0 second", cwd=str(tmp_path))
    assert not list(tmp_path.iterdir())


async def test_a_character_that_arrives_in_two_pieces_is_put_together():
    pieces: list[str] = []
    result = await sandbox_on(LocalSandbox()).exec("cat", stdin="Größe 🐦", on_output=pieces.append)
    assert "".join(pieces) == result.stdout == "Größe 🐦"


async def test_a_download_keeps_links_that_leave_the_folder_and_hard_links(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    (source / "notes.txt").write_text("robin")
    (source / "same.txt").hardlink_to(source / "notes.txt")
    (source / "python").symlink_to("/usr/bin/python3")

    await sandbox_on(LocalSandbox()).download(str(source), target)

    assert (target / "same.txt").read_text() == "robin"
    assert os.readlink(target / "python") == "/usr/bin/python3"


def member(name: str, kind: bytes = tarfile.REGTYPE, to: str = "") -> tarfile.TarInfo:
    made = tarfile.TarInfo(name)
    made.type, made.linkname = kind, to
    return made


@pytest.mark.parametrize(
    "members",
    [
        [member("../outside/new")],
        [member("OUTSIDE/new")],
        [member("link", tarfile.SYMTYPE, "OUTSIDE"), member("link/new")],
        [member("link", tarfile.SYMTYPE, "OUTSIDE/new"), member("link")],
        [member("a", tarfile.SYMTYPE, "OUTSIDE"), member("b", tarfile.LNKTYPE, "a"), member("b/new")],
        [member("link", tarfile.SYMTYPE, "OUTSIDE"), member("link/new", tarfile.SYMTYPE, "x")],
        [member("copy", tarfile.LNKTYPE, "OUTSIDE/secret")],
    ],
    ids=["parent", "absolute", "through a link", "onto a link", "hard link", "link in a link", "read outside"],
)
async def test_a_download_neither_writes_nor_reads_outside_its_folder(members, tmp_path):
    outside, target, programs = tmp_path / "outside", tmp_path / "target", tmp_path / "programs"
    for folder in (outside, target, programs):
        folder.mkdir()
    (outside / "secret").write_text("secret")
    with tarfile.open(programs / "archive", "w") as archive:
        for each in members:
            each.name = each.name.replace("OUTSIDE", str(outside))
            each.linkname = each.linkname.replace("OUTSIDE", str(outside))
            archive.addfile(each, io.BytesIO())
    # An agent can replace any program in its sandbox.
    (programs / "tar").write_text(f"#!/bin/sh\ncat {programs}/archive\n")
    (programs / "tar").chmod(0o755)

    try:
        await sandbox_on(LocalSandbox(path=str(programs))).download(str(tmp_path), target)
    except Exception as error:
        assert not isinstance(error, TransientError), "asking again would give the same archive"

    assert [path.name for path in outside.iterdir()] == ["secret"]
    assert not any(path.is_file() and "secret" in path.read_text() for path in target.iterdir())


async def test_a_creation_that_is_cancelled_leaves_no_sandbox(monkeypatch):
    local = LocalSandbox()
    asked, answered = asyncio.Event(), asyncio.Event()

    async def nothing(*_: Any, **__: Any) -> None: ...

    async def create(*_: Any, **__: Any) -> LocalSandbox:
        asked.set()
        await answered.wait()
        return local

    image = SimpleNamespace(entrypoint=lambda _: image, build=aio(nothing))
    monkeypatch.setattr(modal.App, "lookup", aio(nothing))
    monkeypatch.setattr(modal.Image, "from_registry", lambda _: image)
    monkeypatch.setattr(modal.Sandbox, "create", aio(create))

    creating = asyncio.create_task(ModalProvider().create(SandboxSpec(image="python:3.12")))
    await asked.wait()
    creating.cancel()
    await asyncio.sleep(0)
    answered.set()
    with pytest.raises(asyncio.CancelledError):
        await creating
    assert not local.running
