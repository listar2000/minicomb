"""The `sail` sandbox provider: virtual machines at Sail, in an app called `minicomb`.

It needs the `sail` extra, and a key: in `SAIL_API_KEY`, or from `sail auth login`. Commands run as root, whatever user
the image names. A command that takes too long is killed with everything it started, except the containers that it
started, because they belong to the Docker daemon.

If the connection to a running command breaks, Sail takes it up again, and a part of the output may then be missing. The
provider notices this when it copies a folder, and when the end of the output is lost. It cannot notice a gap elsewhere.
"""

from __future__ import annotations

import asyncio
import base64
import codecs
import io
import math
import re
import tempfile
import time
from collections.abc import AsyncGenerator, Callable, Coroutine, Iterator, Mapping
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

import sail
from sail.errors import (
    ImageBuildError,
    InvalidArgumentError,
    NotFoundError,
    PermissionDeniedError,
    SailboxHostLostError,
    SailboxTerminatedError,
    SailError,
)
from sail.exec_process import AsyncExecProcess
from sail.image import ImageDefinition

from minicomb.archive import pack, unpack
from minicomb.errors import FileProblem, MinicombError, SandboxEnded, SaveGone, SettingsError, TransientError
from minicomb.protocols import ExecResult, Sandbox, SandboxSpec

ROOT = "0:0"

RUN = """
bash -c "$1" bash "$2"
code=$?
printf '\\0%s%03d' "$3" $code
printf '\\0%s%03d' "$3" $code >&2
exit 0
"""
"""Runs the script $1 with the argument $2, and then prints the mark $3 and the exit code on both outputs. For Sail, a
command has ended only once nothing holds its output open, so it would wait for a server in the background. The 0 at the
end says that the mark was printed, also when it does not arrive."""

COMMAND = 'IFS= read -rd "" command; eval "$command"'
"""Runs the command that it reads up to a NUL. What follows is the command's own input. Linux does not take a command of
more than 128 KiB as an argument."""

UNPACK = 'set -e; mkdir -p "$1"; cd "$1"; find . -mindepth 1 -delete; tar -xpf -'
NO_FOLDER = 3
PACK = f"""
cd "$1" || exit {NO_FOLDER}
exec 3> >(wc -c >&2)
tar -cf - . | tee /dev/fd/3
code=${{PIPESTATUS[0]}}
exec 3>&-
wait $!
exit $code
"""
"""Prints the folder $1 as a tar file, and then its size on standard error, because a part of it may get lost."""

MARK_SIZE = len("\0") + 32 + len("000")
"""How long the end that RUN prints is, with a mark of 32 characters."""

KILL = """
for file in /sys/fs/cgroup/workloads/jobs/exec-"$1"-*/cgroup.kill; do
    [[ ! -e $file ]] || echo 1 > "$file"
done
"""
"""Kills everything that the command with the key $1 started. Sail keeps the processes of each command in a control
group, which none can leave by itself. Its own way to kill a command misses those with a session of their own."""

PIECE = 8 * 1024 * 1024
LIMIT_S = 30
"""How long to wait for something that takes Sail a few seconds at most."""


class SailProvider:
    mounts = True
    saves = True

    async def create(self, spec: SandboxSpec) -> Sandbox:
        lifetime_s = math.ceil(spec.lifetime_s)
        with _sail_errors():
            if spec.saved:
                try:
                    box = await sail.Sailbox.from_checkpoint.aio(
                        spec.saved, name="minicomb", max_lifetime_seconds=lifetime_s
                    )
                except NotFoundError as error:
                    raise SaveGone(f"Sail: {error}") from error
                return SailSandbox(box, spec.env, ends_at=time.monotonic() + spec.lifetime_s)
            app = await sail.App.find.aio("minicomb", mint_if_missing=True)
            image = await _build(spec)
            # If this is cancelled, Sail's client removes the sandbox that it asked for.
            box = await sail.Sailbox.create.aio(
                app=app,
                name="minicomb",
                image=image,
                vcpu_count=math.ceil(spec.cpus),
                memory_limit_gib=max(math.ceil(spec.memory_mb / 1024), 2),
                egress_policy=_policy(spec),
                max_lifetime_seconds=lifetime_s,
                # By default a sandbox sleeps when it looks idle, and an agent that waits for its model may look so.
                auto_sleep=sail.AutoSleep.never(),
            )
        return SailSandbox(box, spec.env, ends_at=time.monotonic() + spec.lifetime_s)

    async def stop(self, id: str) -> None:
        with _sail_errors(), suppress(NotFoundError):
            box = await sail.Sailbox.get.aio(id)
            await box.terminate.aio()

    async def forget(self, saved: str) -> None:
        with _sail_errors(), suppress(NotFoundError):
            checkpoint = await sail.SailboxCheckpoint.get.aio(saved)
            await checkpoint.delete.aio()


def _policy(spec: SandboxSpec) -> dict[str, object]:
    """What a sandbox may connect to. Sail lets everything through to a host that it allows, not only HTTPS."""
    if spec.network:
        return sail.EgressPolicy.allow_all()
    return sail.EgressPolicy.allow_only(*spec.reachable) if spec.reachable else sail.EgressPolicy.no_network()


async def _build(spec: SandboxSpec) -> ImageDefinition:
    if spec.build:
        dockerfile = spec.build / "Dockerfile"
        if not dockerfile.is_file() or not dockerfile.resolve().is_relative_to(spec.build.resolve()):
            raise FileProblem("The folder to build has no Dockerfile of its own.")
        with _build_errors(FileProblem, "The Dockerfile does not build."):
            image = await sail.Image.from_dockerfile.aio(dockerfile, context_dir=spec.build)
            image = await image.build.aio()
    else:
        assert spec.image
        with _build_errors(MinicombError, f"Sail cannot use the image {spec.image}."):
            image = await sail.Image.from_registry(spec.image).build.aio()
    return await _set_up(image, spec.setup) if spec.setup else image


async def _set_up(image: ImageDefinition, script: str) -> ImageDefinition:
    """Run `script` on top of `image`. Sail runs the steps of a build as root."""
    encoded = base64.b64encode(script.encode()).decode()
    image = image.run_commands(
        # Encoded, because Sail takes no newline here. An upload would fail when many sandboxes start at once.
        f"echo {encoded} | base64 -d > /minicomb-setup.sh",
        # On its own, because the log repeats the command that failed, and a long one would push out why. The log is one
        # stream, so that an error stays at its end.
        "bash /minicomb-setup.sh 2>&1 && rm /minicomb-setup.sh",
    )
    with _build_errors(TransientError, "The setup of the sandbox failed."):
        return await image.build.aio()


@contextmanager
def _build_errors(kind: type[MinicombError], failed: str) -> Iterator[None]:
    """When an image does not build, raise an error of this `kind`: `failed`, and what Sail says about it."""
    try:
        yield
    except (ImageBuildError, InvalidArgumentError, UnicodeDecodeError) as error:
        raise kind(f"{failed} {_shorten(str(error))}") from error
    except SailError as error:
        # This is also how Sail refuses a Dockerfile with a mistake in it, and an image that does not exist.
        if getattr(error, "rpc_status", "") != "invalid_argument":
            raise
        raise kind(f"{failed} {_shorten(str(error))}") from error


def _shorten(said: str) -> str:
    """The end of a log says why a step failed. That a kind of Linux is not supported comes at the start."""
    return said if len(said) < 5000 else f"{said[:1000]}\n[...]\n{said[-4000:]}"


class SailSandbox:
    def __init__(self, box: sail.Sailbox, env: Mapping[str, str], ends_at: float) -> None:
        self.id = box.sailbox_id
        self._box = box
        self._env = env
        """Given to each command, because Sail does not treat the variables of a whole sandbox as secret."""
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
        exit_code, stderr = await self._run(COMMAND, given, receive, cwd=cwd, env=env, timeout_s=timeout_s)
        receive(b"", final=True)
        return ExecResult(exit_code, "".join(pieces), stderr.decode(errors="replace"))

    # Sail's client can copy folders too, but it refuses to download one with a link that leads out of it.

    async def upload(self, source: Path, target: str) -> None:
        with tempfile.TemporaryFile() as archive:
            await _to_the_end(asyncio.to_thread(pack, source, archive))
            exit_code, stderr = await self._run(UNPACK, archive, lambda _: None, argument=target)
        if exit_code:
            raise MinicombError(f"Could not upload to {target}: {stderr.decode(errors='replace')}")

    async def download(self, source: str, target: Path) -> None:
        with tempfile.TemporaryFile() as archive:
            exit_code, stderr = await self._run(PACK, io.BytesIO(), archive.write, argument=source)
            if exit_code == NO_FOLDER:
                raise FileProblem(f"The sandbox has no folder {source}.")
            # GNU tar exits with 1 when a file changed while it was read, such as the log of a server.
            if exit_code > 1:
                raise MinicombError(f"Could not download {source}: {stderr.decode(errors='replace')}")
            if stderr.split()[-1:] != [b"%d" % archive.tell()]:
                raise TransientError(f"A part of {source} got lost on its way from the Sail sandbox.")
            await _to_the_end(asyncio.to_thread(unpack, archive, target))

    async def save(self, folder: str, keep_s: float) -> str:
        """Sail keeps the whole disk, and so this does not only save `folder`."""
        with _sail_errors():
            checkpoint = await self._box.checkpoint.aio(include_memory=False, ttl_seconds=math.ceil(keep_s))
        return checkpoint.checkpoint_id

    async def restart(self) -> None:
        raise MinicombError("A Sail sandbox is not started again, because it holds all views of an item.")

    async def stop(self) -> None:
        with _sail_errors():
            await self._box.terminate.aio()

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
        mark = uuid4().hex
        errors = bytearray()

        async def follow() -> int:
            process = await starting
            try:
                async with asyncio.TaskGroup() as group:
                    feeding = group.create_task(_feed(process, given))
                    reading = group.create_task(_read(process.stderr_bytes, mark, errors.extend))
                    exit_code = await _read(process.stdout_bytes, mark, receive)
                    if await reading is None:
                        exit_code = None
                    feeding.cancel()
            except ExceptionGroup as failed:
                raise failed.exceptions[0] from None
            if exit_code is not None:
                process.close()
                return exit_code
            exit_code = (await process.wait()).exit_code
            await self._check_running()
            if exit_code == 0:
                raise TransientError("The end of a command's output got lost on its way from the Sail sandbox.")
            # Something killed RUN.
            return exit_code

        limit = self._ends_at + 60 - time.monotonic() if timeout_s is None else timeout_s
        with _sail_errors():
            starting = asyncio.ensure_future(
                self._box.exec.aio(
                    ["bash", "-c", RUN, "bash", script, argument, mark],
                    cwd=cwd,
                    env={**self._env, **(env or {})},
                    user=ROOT,
                    open_stdin=True,
                    output_mode="pipe",  # Nothing is lost, however late it is read.
                    idempotency_key=mark,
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

    async def _kill(self, mark: str, starting: asyncio.Future[AsyncExecProcess], command: asyncio.Task[int]) -> None:
        """Kill a command and everything it started, and wait a little for the end of its output."""
        async with asyncio.timeout(LIMIT_S):
            process = await asyncio.shield(starting)
            # Sail also does this right if the command is only about to start.
            await process.cancel(force=True)
            await self._box.run.aio(["bash", "-c", KILL, "bash", mark], user=ROOT, timeout=5)
            await asyncio.wait({command}, timeout=1)

    async def _check_running(self) -> None:
        """Raise if the sandbox has ended. What failed may work in a new one."""
        async with asyncio.timeout(LIMIT_S):
            box = await sail.Sailbox.get.aio(self.id)
        if box.status in ("terminating", "terminated", "failed"):
            raise SandboxEnded(f"The Sail sandbox has ended: {box.reason or box.status}")


@contextmanager
def _sail_errors() -> Iterator[None]:
    """Raise the errors of Sail as those of minicomb."""
    try:
        yield
    except (SailError, TimeoutError) as error:
        said = f"Sail: {str(error) or type(error).__name__}"
        if isinstance(error, PermissionDeniedError):
            raise SettingsError(f"{said}. The key comes from SAIL_API_KEY.") from error
        # For a sandbox that is only just being stopped, there is no error of its own.
        if isinstance(error, SailboxTerminatedError | SailboxHostLostError) or "cannot be resumed" in said:
            raise SandboxEnded(said) from error
        # 429 also means that the account has as many sandboxes as it may have, and that passes as others stop.
        if (
            isinstance(error, TimeoutError)
            or getattr(error, "retryable", False)
            or getattr(error, "status_code", None) == 429
        ):
            raise TransientError(said) from error
        raise MinicombError(said) from error


async def _feed(process: AsyncExecProcess, given: BinaryIO) -> None:
    """Pass `given` to a process as its input. The process may end without reading all of it."""
    given.seek(0)
    with suppress(BrokenPipeError):
        while piece := await asyncio.to_thread(given.read, PIECE):
            await process.stdin.write(piece)
        await process.stdin.close()


async def _read(output: AsyncGenerator[bytes], mark: str, receive: Callable[[bytes], object]) -> int | None:
    """Pass on what comes before the end that RUN prints, and return the exit code in it, or None if it never comes."""
    end = re.compile(re.escape(f"\0{mark}".encode()) + rb"(\d{3})")
    held = b""
    async for piece in output:
        held += piece
        if found := end.search(held):
            receive(held[: found.start()])
            return int(found[1])
        # The end may have arrived in part.
        start = held.rfind(b"\0", max(len(held) - MARK_SIZE, 0))
        ready = len(held) if start < 0 else start
        receive(held[:ready])
        held = held[ready:]
    receive(held)
    return None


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
