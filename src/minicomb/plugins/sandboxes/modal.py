"""The `modal` sandbox provider: Modal sandboxes, in an app called `minicomb`.

It needs the `modal` extra, and a token: from `modal token new`, or in `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`. Modal
allows a lifetime of up to 24 hours. Commands run as root, whatever user the image names.

A command that takes too long is killed with everything it started. A process escapes only if its environment was
replaced, as `sudo` does, and no running process above it has the command's environment. It may then live until the
sandbox stops, but no call waits for it. A container that the command started goes on too, because it belongs to the
Docker daemon.
"""

from __future__ import annotations

import asyncio
import codecs
import io
import math
import os
import re
import shutil
import tarfile
import tempfile
import time
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager, suppress
from pathlib import Path, PurePosixPath
from typing import BinaryIO, get_args

import modal
from grpclib.exceptions import StreamTerminatedError
from modal.container_process import ContainerProcess
from modal.exception import (
    ConflictError,
    ImageBuildError,
    InternalError,
    InternalFailure,
    InvalidError,
    ResourceExhaustedError,
    ServiceError,
)
from modal.io_streams import StreamReader
from modal.types import SandboxRuntime, SandboxState

from minicomb.errors import FileProblem, MinicombError, SettingsError, TransientError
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
exec 2> /dev/null
find_processes() {
    found=($(grep -l "$1" /proc/[0-9]*/environ | tr -dc '0-9\\n'))
    children=()
    while read -r process parent; do
        children[parent]+=" $process"
    done < <(grep ^PPid: /proc/[0-9]*/status | tr -cs '0-9\\n' ' ')
    for ((i = 0; i < ${#found[@]}; i++)); do found+=(${children[found[i]]}); done
}
for pass in {1..20}; do
    find_processes "$1"
    [[ ${found[*]} == "$stopped" ]] && break
    kill -STOP "${found[@]}"
    stopped=${found[*]}
done
kill -KILL "${found[@]}"
"""
"""Kills every process that has the mark in its environment, which a process normally passes on to all that it starts,
and every descendant of one. They are stopped first, so that none can start another one meanwhile. Modal's own timeout
kills only the first process."""

UNPACK = 'set -e; mkdir -p "$1"; cd "$1"; find . -mindepth 1 -delete; tar -xpf -'
NO_FOLDER = 3
PACK = f'cd "$1" || exit {NO_FOLDER}; tar -cf - .'

PIECE = 8 * 1024 * 1024
LIMIT_S = 30
"""How long to wait for something that takes Modal a few seconds at most."""
LOG_END = "Terminating task due to error"
"""How the last line of the log of a failed build begins."""
LATE_S = 12
"""How long to wait for the lines before the last one. Modal's log can have the last one first."""


class ModalProvider:
    def __init__(self, runtime: SandboxRuntime | None = None) -> None:
        """`runtime` "vm" gives each sandbox its own Linux kernel, which Docker needs. None lets Modal choose."""
        if runtime not in (None, *get_args(SandboxRuntime)):
            raise SettingsError(f'no such runtime "{runtime}"; use {" or ".join(get_args(SandboxRuntime))}')
        self._runtime: SandboxRuntime | None = runtime

    async def create(self, spec: SandboxSpec) -> Sandbox:
        policy = None if spec.network or not spec.reachable else _only(spec.reachable)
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
                    block_network=not spec.network and not policy,
                    outbound_policy=policy,
                    env=dict(spec.env),
                    timeout=math.ceil(spec.lifetime_s),
                    runtime=self._runtime,
                )
            )
            try:
                sandbox = await asyncio.shield(creating)
                await sandbox.wait_until_ready.aio()
            except BaseException:
                await _to_the_end(_discard(creating))
                raise
        return ModalSandbox(sandbox, ends_at=time.monotonic() + spec.lifetime_s)


async def _discard(creating: asyncio.Future[modal.Sandbox]) -> None:
    """Stop a sandbox that nobody will use. Modal may still be starting it. If this fails, its lifetime ends it."""
    with suppress(Exception):
        async with asyncio.timeout(LIMIT_S):
            sandbox = await creating
            await sandbox.terminate.aio()


def _only(host: str) -> modal.OutboundPolicy:
    """Let nothing through but TLS connections to `host`."""
    # Modal knows a connection by the name that the client asks for, so an IP address would never match.
    if not re.search(r"\.[a-z][^.]*$", host.lower()):
        raise SettingsError(
            f'Modal can open a closed network only for a domain name, and "{host}" is not one; set `network = true`'
        )
    route = modal.OutboundRoute
    return modal.OutboundPolicy(routes=[route.tls(domains=[host]), route.any().block()])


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
        if spec.build:
            image = await _built(image, app, FileProblem, "The Dockerfile does not build.")
        else:
            image = await _built(image, app, MinicombError, f"Modal cannot use the image {spec.image}.")
    except (InvalidError, UnicodeDecodeError) as error:
        if spec.build:
            raise FileProblem(f"The Dockerfile does not build: {error}") from error
        raise
    return await _set_up(image, spec.setup, app) if spec.setup else image


async def _set_up(image: modal.Image, script: str, app: modal.App) -> modal.Image:
    """Run `script` on top of `image`, as root like everything on Modal."""
    # In a file, because the log repeats each command, and a long script would push out why it failed.
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, "minicomb-setup.sh").write_text(script)
        image = image.dockerfile_commands(
            "COPY minicomb-setup.sh /",
            # As one stream, so that an error stays at the end of the log.
            "RUN bash /minicomb-setup.sh 2>&1 && rm /minicomb-setup.sh",
            context_dir=folder,
        )
        return await _built(image, app, TransientError, "The setup of the sandbox failed.")


async def _built(image: modal.Image, app: modal.App, kind: type[MinicombError], failed: str) -> modal.Image:
    """Build `image`. If that does not work, raise an error of this `kind`: `failed`, and the end of the log."""
    try:
        return await image.build.aio(app)
    except ImageBuildError as error:
        # Only the text tells a build that Modal stopped from one that failed.
        if "external shut-down" in str(error):
            raise TransientError(f"Modal: {error}") from error
        raise kind(f"{failed} The end of its log:\n{await _build_log(image)}") from error


async def _build_log(image: modal.Image) -> str:
    """The end of the log of a build that failed. Its last lines reach Modal's log some seconds after the failure."""
    deadline = time.monotonic() + LIMIT_S
    ended = False
    while True:
        log = "".join([entry.message async for entry in image.logs.tail.aio()])
        if ended or time.monotonic() > deadline:
            return log[-4000:]
        ended = LOG_END in log
        await asyncio.sleep(LATE_S if ended else 0.5)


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
        if exit_code:
            await self._check_running()
        return ExecResult(exit_code, "".join(pieces), stderr.decode(errors="replace"))

    async def upload(self, source: Path, target: str) -> None:
        with tempfile.TemporaryFile() as archive:
            await _to_the_end(asyncio.to_thread(_pack, source, archive))
            exit_code, stderr = await self._run(UNPACK, archive, lambda _: None, argument=target)
        if exit_code:
            await self._check_running()
            raise MinicombError(f"Could not upload to {target}: {stderr.decode(errors='replace')}")

    async def download(self, source: str, target: Path) -> None:
        with tempfile.TemporaryFile() as archive:
            exit_code, stderr = await self._run(PACK, io.BytesIO(), archive.write, argument=source)
            # Whatever the exit code is, the end of a sandbox may have cut the archive off.
            await self._check_running()
            if exit_code == NO_FOLDER:
                raise FileProblem(f"The sandbox has no folder {source}.")
            # GNU tar exits with 1 when a file changed while it was read, such as the log of a server.
            if exit_code > 1:
                raise MinicombError(f"Could not download {source}: {stderr.decode(errors='replace')}")
            await _to_the_end(asyncio.to_thread(_unpack, archive, target))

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
        """Run `script` in bash with the input `given`, and return its exit code and standard error.

        The end of the sandbox also ends the script, with an exit code or an error that need not say why.
        """
        mark = uuid.uuid4().hex
        errors = bytearray()

        async def follow() -> int:
            process = await starting
            try:
                async with asyncio.TaskGroup() as group:
                    feeding = group.create_task(_feed(process, given))
                    group.create_task(_read(process.stderr, errors.extend))
                    await _read(process.stdout, receive)
                    exit_code = await process.wait.aio()
                    feeding.cancel()
            except ExceptionGroup as failed:
                raise failed.exceptions[0] from None
            return exit_code

        limit = self._ends_at + 60 - time.monotonic() if timeout_s is None else timeout_s
        async with self._errors():
            starting = asyncio.ensure_future(
                self._sandbox.exec.aio(
                    "bash", "-c", script, "bash", argument, workdir=cwd, env={**(env or {}), MARK: mark}, text=False
                )
            )
            command = asyncio.create_task(follow())
            try:
                done, _ = await asyncio.wait({command}, timeout=limit)
                exit_code = await command if done else 124
            except BaseException:
                with suppress(Exception):
                    await _to_the_end(self._kill(mark, starting, command))
                raise
            else:
                if not done:
                    await _to_the_end(self._kill(mark, starting, command))
                return exit_code, bytes(errors)
            finally:
                command.cancel()
                await asyncio.wait({asyncio.gather(command, return_exceptions=True)}, timeout=1)

    async def _kill(
        self, mark: str, starting: asyncio.Future[ContainerProcess[bytes]], command: asyncio.Task[int]
    ) -> None:
        """Kill a command and everything it started, and wait a little for the end of its output.

        A process that escapes may keep the output open, so it need not end.
        """
        async with asyncio.timeout(LIMIT_S):
            await asyncio.wait({starting})
            for _ in range(3):
                # Modal may still be starting it, so only a look after its end is sure to find everything.
                ended = command.done()
                killing = await self._sandbox.exec.aio("bash", "-c", KILL, "bash", mark, timeout=5)
                await killing.wait.aio()
                if ended:
                    return
                await asyncio.wait({command}, timeout=1)

    @asynccontextmanager
    async def _errors(self) -> AsyncIterator[None]:
        """As `_modal_errors`, and say so when the error comes from a sandbox that has ended."""
        try:
            with _modal_errors():
                yield
        except modal.exception.Error:
            await self._check_running()
            raise

    async def _check_running(self) -> None:
        """Raise if the sandbox has ended. What failed may work in a new one."""
        with _modal_errors():
            async with asyncio.timeout(LIMIT_S):
                status = await self._sandbox.status.aio()
        if status.state in (SandboxState.TERMINATING, SandboxState.TERMINATED):
            raise TransientError(f"The Modal sandbox has ended: {status.message or status.termination_reason_name}")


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


async def _read(stream: StreamReader[bytes], receive: Callable[[bytes], object]) -> None:
    async for piece in stream:
        receive(piece)


async def _to_the_end(work: Coroutine[None, None, None]) -> None:
    """Wait for `work`, however often the call is cancelled meanwhile, so that nothing goes on after it."""
    working = asyncio.ensure_future(work)
    cancelled = None
    while not working.done():
        try:
            await asyncio.wait({working})
        except asyncio.CancelledError as error:
            cancelled = error
    if cancelled:
        raise cancelled from working.exception()
    await working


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

    The folders in it keep their modes, except that the owner can always read and change them. If not, only root could
    copy or remove a workspace in which an agent made a folder read-only.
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
                if path != target:
                    path.chmod(member.mode & 0o777 | 0o700)
            elif content.issym():
                links[path] = content.linkname
            elif content.isfile() and (opened := tar.extractfile(content)):
                with path.open("xb") as file:
                    shutil.copyfileobj(opened, file)
                path.chmod(member.mode & 0o777)
                os.utime(path, (member.mtime, member.mtime))
    for path, destination in links.items():
        path.symlink_to(destination)
