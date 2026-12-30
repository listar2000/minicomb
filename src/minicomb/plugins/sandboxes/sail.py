"""The `sail` sandbox provider: virtual machines at Sail, in an app called `minicomb`.

It needs the `sail` extra, and a key: in `SAIL_API_KEY`, or from `sail auth login`. Commands run as root, whatever user
the image names. A command that takes too long is killed with everything it started, except the containers that it
started, because they belong to the Docker daemon.

The connection to a running command breaks when the sandbox is saved, and Sail then loses a part of the output without
saying so. So the sandbox keeps a copy of what a command prints, and the provider reads there what did not arrive.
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
from typing import BinaryIO, Literal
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
keep() { exec /usr/bin/perl -e "$program" "$@" 2> /dev/null; }
script=$1 argument=$2 mark=$3 program=$4
shift 4
exec 3> >(keep stdout "$mark" "$@") 4> >(keep stderr "$mark" "$@" 3>&- >&2)
bash -c "$script" bash "$argument" >&3 2>&4 3>&- 4>&-
code=$?
printf '\\0%s%03d' "$mark" $code >&3
printf '\\0%s%03d' "$mark" $code >&4
exit 0
"""
"""Runs the script $1 with the argument $2, and passes both outputs through KEEP, which is $4. At the end it prints the
mark $3 and the exit code on both. For Sail, a command has ended only once nothing holds its output open, so it would
wait for a server in the background."""

KEPT = "/state/exec/minicomb"
"""The folder in the sandbox for the copies. The one around it belongs to Sail. Only root can read it, and an agent with
a view of its own does not see it."""

KEEP = r"""
use strict;
my ($name, $mark, $folder, @finished) = @ARGV;
unlink map { glob "$folder/$_.$name" } @finished;
mkdir $folder, 0700;
my $kept = open my $copy, ">", "$folder/$mark.$name";
my ($size, $number, $code) = (0, 0, "...");
while ($code eq "...") {
    # More than a pipe holds, so that no mark of RUN is cut in two. Without anything, something has killed RUN.
    sysread STDIN, my $piece, 1 << 20 or exit 1;
    my $end = index $piece, "\0$mark";
    ($piece, $code) = (substr($piece, 0, $end), substr($piece, $end + 1 + length $mark, 3)) if $end >= 0;
    $size += length $piece;
    my $said = sprintf "\0%s%016d%016d%s", $mark, $size, ++$number, $code;
    my $new = $code eq "..." ? $piece : $piece . $said;
    $kept &&= syswrite($copy, $new) == length $new;  # With a full disk there is no copy, but the output still arrives.
    syswrite STDOUT, $piece . $said;
}
close STDOUT;
1 while sysread STDIN, my $late, 1 << 16;  # A process in the background may go on printing.
"""
"""Passes on one output of a command up to the mark of RUN, and keeps a copy of it until the next command starts. After
each piece it prints a mark of its own, with the size of the output so far and the number of the mark, so that a gap is
noticed. In Perl, which every Debian and Ubuntu has, because it starts about four times as fast as Python."""

COMMAND = 'IFS= read -rd "" command; eval "$command"'
"""Runs the command that it reads up to a NUL. What follows is the command's own input. Linux does not take a command of
more than 128 KiB as an argument."""

UNPACK = 'set -e; mkdir -p "$1"; cd "$1"; find . -mindepth 1 -delete; tar -xpf -'
NO_FOLDER = 3
PACK = f'cd "$1" || exit {NO_FOLDER}; tar -cf - .'

MARK_SIZE = len("\0") + 32 + 16 + 16 + 3
"""How long a mark of KEEP is."""

KILL = """
for file in /sys/fs/cgroup/workloads/jobs/exec-"$1"-*/cgroup.kill; do
    [[ ! -e $file ]] || echo 1 > "$file"
done
"""
"""Kills everything that the command with the key $1 started. Sail keeps the processes of each command in a control
group, which none can leave by itself. Its own way to kill a command misses those with a session of their own."""

PIECE = 8 * 1024 * 1024
LOST = "A part of a command's output got lost on its way from the Sail sandbox."
LIMIT_S = 120
"""How long to wait for something that Sail does at once, except while it saves the sandbox. That may take 30 s."""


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
                except SailError as error:  # While a save is being deleted, there is no error of its own.
                    if not isinstance(error, NotFoundError) and "no longer available" not in str(error):
                        raise
                    raise SaveGone(f"Sail: {error}") from error
                sandbox = SailSandbox(box, spec.env, ends_at=time.monotonic() + spec.lifetime_s)
                sandbox._finished = ["*"]  # The copies that the save has are of no use any more.
                return sandbox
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
        self._finished: list[str] = []
        """The marks of commands whose outputs the sandbox need not keep any longer."""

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
                    reading = group.create_task(self._read(process, "stderr", mark, errors.extend))
                    exit_code = await self._read(process, "stdout", mark, receive)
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
                raise TransientError(LOST)
            # Something killed RUN.
            return exit_code

        limit = self._ends_at + 60 - time.monotonic() if timeout_s is None else timeout_s
        finished, self._finished = self._finished, []
        with _sail_errors():
            starting = asyncio.ensure_future(
                self._box.exec.aio(
                    ["bash", "-c", RUN, "bash", script, argument, mark, KEEP, KEPT, *finished],
                    cwd=cwd,
                    env={**self._env, **(env or {})},
                    user=ROOT,
                    open_stdin=True,
                    output_mode="pipe",  # The command waits when we read too slowly.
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
                self._finished.append(mark)

    async def _read(
        self,
        process: AsyncExecProcess,
        name: Literal["stdout", "stderr"],
        mark: str,
        receive: Callable[[bytes], object],
    ) -> int | None:
        """Pass on one output of a command, whole and in order, and return the exit code at its end. It is None if there
        is no end, because something killed RUN."""
        copy = f"{KEPT}/{mark}.{name}"

        async def pieces() -> AsyncGenerator[bytes]:
            async for piece in process.stdout_bytes if name == "stdout" else process.stderr_bytes:
                yield piece
            if (await process.wait()).exit_code == 0:
                yield await self._print(f"tail -c {MARK_SIZE} {copy}", MARK_SIZE)

        marks = re.compile(re.escape(f"\0{mark}".encode()) + rb"(\d{16})(\d{16})(\d{3}|\.{3})")
        held = b""
        size = number = 0
        async for piece in pieces():
            held += piece
            while found := marks.search(held):
                part, held = held[: found.start()], held[found.end() :]
                new_size, new_number, exit_code = int(found[1]), int(found[2]), found[3]
                if (size + len(part), number + 1) == (new_size, new_number):
                    receive(part)
                else:
                    for start in range(size, new_size, PIECE):
                        length = min(PIECE, new_size - start)
                        receive(await self._print(f"tail -c +{start + 1} {copy} | head -c {length}", length))
                size, number = new_size, new_number
                if exit_code != b"...":
                    return int(exit_code)
        return None

    async def _print(self, command: str, size: int) -> bytes:
        """Run a command that prints `size` bytes, and return them. This may get lost too, so try it a few times."""
        for _ in range(10):
            process = await self._box.exec.aio(["bash", "-c", command], user=ROOT, output_mode="pipe")
            printed = b"".join([piece async for piece in process.stdout_bytes])
            if len(printed) == size:
                return printed
        raise TransientError(LOST)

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
