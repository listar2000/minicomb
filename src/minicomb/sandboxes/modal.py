"""The `modal` sandbox provider: Modal sandboxes, in an app called `minicomb`.

It needs the `modal` extra, and a token: from `modal token new`, or in `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`. Modal
allows a lifetime of up to 24 hours.
"""

from __future__ import annotations

import asyncio
import codecs
import io
import math
import os
import shutil
import tarfile
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from pathlib import Path, PurePosixPath
from typing import BinaryIO

import modal
from grpclib.exceptions import StreamTerminatedError
from modal.container_process import ContainerProcess
from modal.exception import (
    ConflictError,
    ImageBuildError,
    InternalError,
    InternalFailure,
    InvalidError,
    NotFoundError,
    ResourceExhaustedError,
    ServiceError,
)
from modal.types import SandboxState

from minicomb.errors import FileProblem, MinicombError, TransientError
from minicomb.protocols import ExecResult, Sandbox, SandboxSpec

TRANSIENT = (
    ServiceError,
    InternalError,
    InternalFailure,
    ResourceExhaustedError,
    modal.exception.ConnectionError,
    modal.exception.TimeoutError,
    StreamTerminatedError,
    ConnectionError,
    TimeoutError,
)

MARK = "MINICOMB_COMMAND"
"""The environment variable that tells which command a process in the sandbox belongs to."""

RUN = 'IFS= read -rd "" command; eval "$command"'
"""Runs the command that it reads up to a NUL. What follows is the command's own input. Modal does not take a command
of more than 64 KiB as an argument."""

KILL = """
while pids=$(grep -ls "$1" /proc/[0-9]*/environ | tr -dc '0-9\\n'); [ "$pids" ]; do kill -9 $pids; done 2>/dev/null
"""
"""Kills every process that has the mark in its environment, which a process passes on to all that it starts. Modal's
own timeout kills only the first one."""

UNPACK = 'set -e; mkdir -p "$1"; cd "$1"; find . -mindepth 1 -delete; tar -xpf -'
PACK = 'cd "$1" || exit 3; tar -cf - .'

PIECE = 8 * 1024 * 1024
LIMIT_S = 30
"""How long to wait for something that takes Modal a few seconds at most."""
LOG_END = "Terminating task due to error"
"""How the last line of the log of a failed build begins."""


class ModalProvider:
    async def create(self, spec: SandboxSpec) -> Sandbox:
        with _modal_errors():
            app = await modal.App.lookup.aio("minicomb", create_if_missing=True)
            image = await _build(spec, app)
            creating = asyncio.ensure_future(
                modal.Sandbox.create.aio(
                    "sleep",
                    "infinity",
                    app=app,
                    image=image,
                    # Only a request: Modal removes a sandbox that passes a memory limit, with the work in it.
                    memory=spec.memory_mb,
                    cpu=(spec.cpus, spec.cpus),
                    block_network=not spec.network,
                    env=dict(spec.env),
                    timeout=math.ceil(spec.lifetime_s),
                )
            )
            try:
                sandbox = await asyncio.shield(creating)
                await sandbox.wait_until_ready.aio()
            except BaseException:
                await asyncio.shield(_discard(creating))
                raise
        return ModalSandbox(sandbox, ends_at=time.monotonic() + spec.lifetime_s)


async def _discard(creating: asyncio.Future[modal.Sandbox]) -> None:
    """Stop a sandbox that nobody will use. Modal may still be starting it. If this fails, its lifetime ends it."""
    with suppress(Exception):
        sandbox = await asyncio.wait_for(creating, LIMIT_S)
        await sandbox.terminate.aio()


async def _build(spec: SandboxSpec, app: modal.App) -> modal.Image:
    if spec.build:
        dockerfile = spec.build / "Dockerfile"
        if not dockerfile.is_file() or not dockerfile.resolve().is_relative_to(spec.build.resolve()):
            raise FileProblem("The folder to build has no Dockerfile of its own.")
        image = modal.Image.from_dockerfile(dockerfile, context_dir=spec.build)
    else:
        assert spec.image
        image = modal.Image.from_registry(spec.image)
    # An entry point would get `sleep infinity` as its arguments, and the sandbox would end with it.
    image = image.entrypoint([])
    try:
        return await image.build.aio(app)
    except ImageBuildError as error:
        # Only the text tells a build that Modal stopped from one that failed.
        if "external shut-down" in str(error):
            raise TransientError(f"Modal: {error}") from error
        log = await _build_log(image)
        if spec.build:
            raise FileProblem(f"The Dockerfile does not build. The end of its log:\n{log}") from error
        raise MinicombError(f"Modal cannot use the image {spec.image}:\n{log}") from error
    except (InvalidError, UnicodeDecodeError) as error:
        if spec.build:
            raise FileProblem(f"The Dockerfile does not build: {error}") from error
        raise


async def _build_log(image: modal.Image) -> str:
    """The end of the log of a build that failed. Its last lines reach Modal's log some seconds after the failure."""
    deadline = time.monotonic() + LIMIT_S
    while True:
        log = "".join([entry.message async for entry in image.logs.tail.aio()])
        if LOG_END in log or time.monotonic() > deadline:
            return log[-4000:]
        await asyncio.sleep(0.5)


class ModalSandbox:
    def __init__(self, sandbox: modal.Sandbox, ends_at: float) -> None:
        self._sandbox = sandbox
        self._ends_at = ends_at

    async def exec(
        self,
        command: str,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        stdin: str | None = None,
        timeout_s: float | None = None,
        on_output: Callable[[str], None] | None = None,
    ) -> ExecResult:
        if "\0" in command:
            raise ValueError("A command cannot contain a NUL character.")
        pieces: list[str] = []
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

        def receive(piece: bytes, final: bool = False) -> None:
            if text := decoder.decode(piece, final):
                pieces.append(text)
                if on_output:
                    on_output(text)

        given = io.BytesIO(f"{command}\0{stdin or ''}".encode())
        exit_code, stderr = await self._run(RUN, given, receive, cwd=cwd, env=env, timeout_s=timeout_s)
        receive(b"", final=True)
        return ExecResult(exit_code, "".join(pieces), stderr.decode(errors="replace"))

    async def upload(self, source: Path, target: str) -> None:
        with tempfile.TemporaryFile() as archive:
            await _in_thread(lambda: _pack(source, archive))
            exit_code, stderr = await self._run(UNPACK, archive, lambda _: None, argument=target)
        if exit_code:
            raise MinicombError(f"Could not upload to {target}: {stderr.decode(errors='replace')}")

    async def download(self, source: str, target: Path) -> None:
        with tempfile.TemporaryFile() as archive:
            exit_code, stderr = await self._run(PACK, io.BytesIO(), archive.write, argument=source)
            # GNU tar exits with 1 when a file changed while it was read, such as the log of a server.
            if exit_code > 1:
                raise MinicombError(f"Could not download {source}: {stderr.decode(errors='replace')}")
            await _in_thread(lambda: _unpack(archive, target))

    async def stop(self) -> None:
        with _modal_errors():
            await self._sandbox.terminate.aio()

    async def _run(
        self,
        script: str,
        given: BinaryIO,
        receive: Callable[[bytes], object],
        *,
        argument: str = "",
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        timeout_s: float | None = None,
    ) -> tuple[int, bytes]:
        """Run `script` in bash with the input `given`, and return its exit code and standard error."""
        mark = uuid.uuid4().hex

        async def follow() -> tuple[int, bytes]:
            process = await self._sandbox.exec.aio(
                "bash", "-c", script, "bash", argument, workdir=cwd, env={**(env or {}), MARK: mark}, text=False
            )
            try:
                async with asyncio.TaskGroup() as group:
                    feeding = group.create_task(_feed(process, given))
                    errors = group.create_task(process.stderr.read.aio())
                    async for piece in process.stdout:
                        receive(piece)
                    exit_code = await process.wait.aio()
                    feeding.cancel()
            except ExceptionGroup as failed:
                raise failed.exceptions[0] from None
            return exit_code, errors.result()

        limit = self._ends_at + 60 - time.monotonic() if timeout_s is None else timeout_s
        with _modal_errors():
            command = asyncio.create_task(follow())
            try:
                done, _ = await asyncio.wait({command}, timeout=limit)
                if not done:
                    await self._kill(mark, command)
                exit_code, stderr = await command
                if done and exit_code in (128, 137):
                    await self._check_running()
                return exit_code if done else 124, stderr
            except (ConflictError, NotFoundError):
                await self._check_running()
                raise
            except BaseException:
                with suppress(Exception):
                    await asyncio.shield(self._kill(mark, command))
                raise
            finally:
                command.cancel()

    async def _kill(self, mark: str, command: asyncio.Task[tuple[int, bytes]]) -> None:
        """Kill a command and everything it started.

        Modal may still be starting it, so only a look after its end is sure to find everything.
        """
        async with asyncio.timeout(LIMIT_S):
            ended = False
            while not ended:
                ended = command.done()
                killing = await self._sandbox.exec.aio("bash", "-c", KILL, "bash", mark, timeout=10)
                await killing.wait.aio()
                await asyncio.wait({command}, timeout=1)

    async def _check_running(self) -> None:
        """Raise if the sandbox has ended, which looks as if somebody had killed the command."""
        status = await self._sandbox.status.aio()
        if status.state in (SandboxState.TERMINATING, SandboxState.TERMINATED):
            raise MinicombError(f"The Modal sandbox has ended: {status.message or status.termination_reason_name}")


@contextmanager
def _modal_errors() -> Iterator[None]:
    """Raise `TransientError` for the errors of Modal that may go away."""
    try:
        yield
    except TRANSIENT as error:
        raise TransientError(f"Modal: {str(error) or type(error).__name__}") from error


async def _feed(process: ContainerProcess[bytes], given: BinaryIO) -> None:
    """Pass `given` to a process as its input. The process may end without reading all of it."""
    given.seek(0)
    with suppress(ConflictError):
        while piece := await asyncio.to_thread(given.read, PIECE):
            process.stdin.write(piece)
            await process.stdin.drain.aio()
        process.stdin.write_eof()
        await process.stdin.drain.aio()


async def _in_thread(work: Callable[[], None]) -> None:
    """As `asyncio.to_thread`, but a cancelled call ends only when the thread has, so it cannot go on writing files."""
    working = asyncio.ensure_future(asyncio.to_thread(work))
    try:
        await asyncio.shield(working)
    finally:
        await asyncio.wait({working})


def _pack(source: Path, archive: BinaryIO) -> None:
    def as_root(member: tarfile.TarInfo) -> tarfile.TarInfo:
        member.uid = member.gid = 0
        member.uname = member.gname = ""
        return member

    # Not every `tar` can read the names of Python's own default format.
    with tarfile.open(fileobj=archive, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for path in source.iterdir():
            tar.add(path, path.name, filter=as_root)


def _unpack(archive: BinaryIO, target: Path) -> None:
    """Make `target` equal the folder in `archive`.

    An agent may have made the archive so that it writes elsewhere. So no name may leave `target`, and the links, which
    may point anywhere, are made last. By then every folder and file is in place, so nothing is made through a link.
    """
    target.mkdir(parents=True, exist_ok=True)
    for path in target.iterdir():
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()

    archive.seek(0)
    links: dict[Path, str] = {}
    with tarfile.open(fileobj=archive, mode="r:") as tar:
        members = {member.name: member for member in tar}
        for name, member in members.items():
            if name.startswith("/") or ".." in PurePosixPath(name).parts:
                raise MinicombError(f"The sandbox sent a file that lies outside the folder: {name}")
            path = target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            content = members[member.linkname] if member.islnk() else member
            if content.isdir():
                path.mkdir(exist_ok=True)
            elif content.issym():
                links[path] = content.linkname
            elif content.isfile() and (opened := tar.extractfile(content)):
                with path.open("xb") as file:
                    shutil.copyfileobj(opened, file)
                path.chmod(member.mode & 0o777)
                os.utime(path, (member.mtime, member.mtime))
    for path, destination in links.items():
        path.symlink_to(destination)
