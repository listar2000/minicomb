"""The `docker` sandbox provider: containers on this machine, through the `docker` command.

The image needs bash. A Dockerfile is built with a network, also when the sandbox has none. What `setup` did stays in
the cache of BuildKit, although its image is removed with the sandbox. Docker's old builder does not keep it.
"""

from __future__ import annotations

import asyncio
import codecs
import math
import os
import re
import shutil
import signal
import tarfile
import tempfile
from collections.abc import Callable, Coroutine, Mapping
from contextlib import suppress
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import IO, Any
from uuid import uuid4

from minicomb.errors import FileProblem, MinicombError, SandboxEnded, SettingsError, TransientError
from minicomb.protocols import ExecResult, Sandbox, SandboxSpec

LIMIT_S = 120
"""How long Docker may take over something that is usually quick. The rest may take as long as the sandbox lives."""

KILL_LIMIT_S = 30
"""How long killing a command may take. After that, its whole sandbox is removed."""

PROCESSES = 4096
"""How many processes a container may have, so that one that starts them without end does not stop this machine."""

LOG_END = 4000
"""How many characters of a build log to show."""

SET_UP = "-set-up"
"""What the name of the image with the result of `setup` ends with."""

PASSING = (
    "cannot connect to the docker daemon",
    "failed to connect to the docker api",
    "error during connect",
    "no such container",
    "is not running",
    "timeout",
    "timed out",
    "deadline exceeded",
    "connection refused",
    "connection reset",
    "unexpected eof",
    ": eof",
    "unreachable",
    "no such host",
    "server misbehaving",
    "temporary failure",
    "toomanyrequests",
    "too many requests",
    "500 internal server error",
    "502 bad gateway",
    "503 service unavailable",
    "504 gateway",
)
"""What Docker says, in lowercase, when the same call may work later or in a new sandbox."""

STEP_FAILED = ("did not complete successfully", "returned a non-zero code")
"""What Docker's two builders say when a command in the Dockerfile fails."""

# The first process of a container. When it ends, so does everything else, and Docker removes the container. That needs
# no minicomb. It ignores SIGTERM, so an agent that runs `pkill sleep` keeps its sandbox.
LIVE = "trap '' TERM; exec sleep \"$0\""

SHELL = ("/sbin/docker-init", "-s", "--", "bash", "-c")
"""Runs a script in a container. `docker run --init` puts `docker-init` there, and KILL says what it is for."""

VARIABLE = "MINICOMB_ENV_"
"""What the names of a command's variables begin with on their way to RUN. The `docker` command gets them too, and HOME
or DOCKER_HOST would change what that does."""

# Reads a command up to a NUL and runs it. What follows is the command's own input. As an argument, a command could not
# be longer than ARGUMENT, and one with `pkill -f` would find its own text in the list of processes and kill itself.
# This is one line, so that bash counts the lines of the command from 1 in its messages. Its $1 is a mark for KILL.
RUN = (
    'IFS= read -rd ""; set -- "$REPLY" "${!MINICOMB_ENV_@}"; unset REPLY; '
    'while [[ $2 ]]; do export "${2#MINICOMB_ENV_}=${!2}"; unset "$2"; set -- "$1" "${@:3}"; done; '
    'eval "set --; $1"'
)

ARGUMENT = 128 * 1024
"""How many bytes Linux takes in one argument or variable, with the NUL that ends it."""

OF_BASH = re.compile(
    "_|UID|EUID|PPID|GROUPS|S?RANDOM|SECONDS|EPOCH(SECONDS|REALTIME)|LINENO|HISTCMD|DIRSTACK|FUNCNAME|SHELLOPTS"
    "|BASH(OPTS|PID|_(ALIASES|ARG[CV]|CMDS|COMMAND|LINENO|SOURCE|VERSINFO))"
)
"""The variables that bash sets itself, so a command would not see the value it was given."""

# Kills the command whose RUN got the mark $0, and all that it started. Ending `docker exec` would leave them running.
# A process that loses its parent becomes a child of the command's `docker-init -s`, even in a session of its own. So
# killing the children of that one until it has none reaches everything. It is stopped meanwhile, because it would end
# with the command and lose the others. The script starts no process, because PROCESSES may be used up.
KILL = """
exec 2> /dev/null
find_children() {
    children=()
    for stat in /proc/[0-9]*/stat; do
        line=
        read -rd '' line < "$stat"  # to the end, because a name may hold a newline
        [[ $line ]] || continue
        after_name=(${line##*) })
        [[ ${after_name[0]} == Z || ${after_name[1]} != "$1" ]] || children+=("${line%% *}")
    done
}
find_children 0
for init in "${children[@]}"; do
    mapfile -d '' words < "/proc/$init/cmdline"
    [[ $init != $$ && ${words[*]} == *"$0"* ]] || continue
    kill -STOP "$init"
    # A process can be read just before its parent dies, and is then missed once. So nothing has to be found twice.
    for ((empty = 0; empty < 2; empty++)); do
        find_children "$init"
        [[ ! ${children[*]} ]] || { kill -KILL "${children[@]}"; empty=-1; }
    done
    kill -KILL "$init"
done
"""

# Makes $0 an empty folder. A folder that exists stays, because it may be the working folder of a running process.
EMPTY = """
shopt -s dotglob nullglob
[[ -d $0 && ! -L $0 ]] || rm -rf -- "$0"
mkdir -p -- "$0" || exit
entries=("$0"/*)
# In parts, because the names of all could be too long for one `rm`.
for ((i = 0; i < ${#entries[@]}; i += 1000)); do rm -rf -- "${entries[@]:i:1000}" || exit; done
"""


class DockerProvider:
    mounts = False
    saves = False

    def check(self, spec: SandboxSpec) -> None:
        if spec.reachable and not spec.network:
            raise SettingsError(
                f"docker cannot open a closed network for {', '.join(spec.reachable)} alone; set `network = true`, or "
                "use another sandbox provider, such as `modal`"
            )

    async def create(self, spec: SandboxSpec) -> Sandbox:
        self.check(spec)
        name = f"minicomb-{uuid4().hex}"
        image = name if spec.build else spec.image
        if not image:
            raise ValueError("a sandbox needs an image or a folder with a Dockerfile")
        sandbox = DockerSandbox(name, spec)
        try:
            if spec.build:
                await _build(spec.build, name, limit_s=spec.lifetime_s)
            elif (await _docker("image", "inspect", image)).exit_code:
                await _checked("pull", "--quiet", image, limit_s=spec.lifetime_s)
            if spec.setup:
                await _set_up(image, spec.setup, name + SET_UP, limit_s=spec.lifetime_s)
                image = name + SET_UP
            # This ends even when it is cancelled, so that `stop` finds the container.
            await _to_the_end(_start(image, name, spec))
            shell = await _docker("exec", name, *SHELL, ":")
            if shell.exit_code:
                kind = FileProblem if spec.build else MinicombError
                raise kind(f"the image cannot be a sandbox, because bash does not run in it: {_said(shell)}")
        except BaseException:
            with suppress(MinicombError):
                await sandbox.stop()
            raise
        return sandbox

    async def stop(self, id: str) -> None:
        """The images that were built for the sandbox may stay."""
        await _to_the_end(_remove(id))

    async def forget(self, saved: str) -> None:
        """Docker has no saves."""


class DockerSandbox:
    """One container. The images that were built for it have the same name, and that name with SET_UP."""

    def __init__(self, name: str, spec: SandboxSpec) -> None:
        self.id = name
        self._name = name
        self._spec = spec
        self._variables = _variables(spec.env)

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
            raise ValueError("a command cannot contain a NUL character")
        variables = {**self._variables, **_variables(env or {})}
        # Without a value, so that a secret does not show in this machine's list of processes.
        options = [word for name in variables for word in ("--env", name)]
        if cwd is not None:
            options += ["--workdir", cwd]
        mark = uuid4().hex
        arguments = ["exec", "--interactive", *options, self._name, *SHELL, RUN, "bash", mark]
        given = f"{command}\0{stdin or ''}"
        running = asyncio.create_task(
            _docker(*arguments, env=variables, stdin=given, on_output=on_output, limit_s=None)
        )
        try:
            async with asyncio.timeout(timeout_s):
                result = await asyncio.shield(running)
        except TimeoutError:
            await _to_the_end(self._kill(mark, running))
            return replace(running.result(), exit_code=124)
        except BaseException:
            with suppress(MinicombError):
                await _to_the_end(self._kill(mark, running))
            raise
        if result.exit_code:
            await self._check_running()
        return result

    async def upload(self, source: Path, target: str) -> None:
        _check_absolute(target)
        with tempfile.TemporaryFile() as archive:
            await _to_the_end(asyncio.to_thread(_pack, source, target, archive))
            await self._check(await _docker("exec", self._name, "bash", "-c", EMPTY, target))
            limit_s = self._spec.lifetime_s
            await self._check(await _docker("cp", "-", f"{self._name}:/", stdin=archive, limit_s=limit_s))

    async def download(self, source: str, target: Path) -> None:
        _check_absolute(source)
        with tempfile.TemporaryFile() as archive:
            copied = await _docker("cp", f"{self._name}:{source}/.", "-", stdout=archive, limit_s=self._spec.lifetime_s)
            if any(sign in copied.stderr.lower() for sign in ("could not find the file", "not a directory")):
                await self._check_running()
                raise FileProblem(f"the sandbox has no folder {source}")
            await self._check(copied)
            await _to_the_end(asyncio.to_thread(_unpack, archive, target))

    async def save(self, folder: str, keep_s: float) -> str:
        raise MinicombError("docker cannot save a sandbox")

    async def restart(self) -> None:
        # To the end, because a container that is stopped and not started again would look like one that has ended.
        await self._check(await _to_the_end(_docker("restart", "-t", "0", self._name)))

    async def stop(self) -> None:
        await _to_the_end(self._remove())

    async def _remove(self) -> None:
        await _remove(self._name)
        # Only the names go while another sandbox has the same image, because that has a name of its own for it.
        built = [self._name] if self._spec.build else []
        if self._spec.setup:
            built.append(self._name + SET_UP)
        if built:
            await _docker("image", "rm", *built)

    async def _kill(self, mark: str, running: asyncio.Task[ExecResult]) -> None:
        """Kill a command and everything it started, and wait for `running`, which is its `docker exec`."""
        try:
            async with asyncio.timeout(KILL_LIMIT_S):
                ended = False
                while not ended:  # More than once, because the command may not have begun yet.
                    await _docker("exec", self._name, "bash", "-c", KILL, mark)
                    ended, _ = await asyncio.wait([running], timeout=0.2)
        except TimeoutError:
            running.cancel()
            await self.stop()
            raise SandboxEnded("a command could not be killed, so its sandbox was removed") from None

    async def _check(self, result: ExecResult) -> None:
        """Raise when a part of a copy failed."""
        if result.exit_code:
            await self._check_running()
            raise _error(_said(result))

    async def _check_running(self) -> None:
        """Tell a call that failed from a sandbox that ended, because Docker may give only an exit code for both."""
        state = await _docker("container", "inspect", "--format", "{{.State.Running}}", self._name)
        if state.stdout.strip() != "true":
            reason = state.stderr.strip() or "its lifetime_s may be too short"
            raise SandboxEnded(f"the sandbox has ended: {reason}")


async def _remove(name: str) -> None:
    removed = await _docker("rm", "--force", "--volumes", name)
    said = removed.stderr.lower()
    if removed.exit_code and "no such container" not in said and "already in progress" not in said:
        raise _error(_said(removed))


def _variables(env: Mapping[str, str]) -> dict[str, str]:
    """`env` with the names that RUN expects."""
    for name, value in env.items():
        if not (name.isascii() and name.isidentifier()) or OF_BASH.fullmatch(name):
            raise ValueError(f'a command cannot get an environment variable called "{name}", because of bash')
        if len(f"{VARIABLE}{name}={value}".encode()) >= ARGUMENT:
            raise ValueError(f"the environment variable {name} is longer than 128 KB; pass it as `stdin` or in a file")
    return {f"{VARIABLE}{name}": value for name, value in env.items()}


def _check_absolute(folder: str) -> None:
    if not folder.startswith("/"):
        raise ValueError(f'the path of a folder in a sandbox has to be absolute, and "{folder}" is not')


async def _start(image: str, name: str, spec: SandboxSpec) -> None:
    await _checked(
        *("run", "--detach", "--rm", "--init", "--pull", "never", "--name", name, "--user", "0"),
        *("--cpus", f"{spec.cpus:g}", "--memory", f"{spec.memory_mb}m", "--pids-limit", str(PROCESSES)),
        *(() if spec.network else ("--network", "none")),
        *("--entrypoint", "sh", image, "-c", LIVE, str(math.ceil(spec.lifetime_s))),
    )


async def _build(folder: Path, name: str, *, limit_s: float) -> None:
    try:
        async with asyncio.timeout(limit_s):
            built = await _docker("build", "--tag", name, str(folder.resolve()), limit_s=None)
    except TimeoutError:
        # Most likely a command in it that never ends, such as a server.
        raise FileProblem(f"the Dockerfile did not build within {limit_s:g} seconds") from None
    if not built.exit_code:
        return
    # The last error is Docker's own. The ones before it may be what a command in the Dockerfile printed.
    error = _error(built.stderr.rpartition("ERROR: ")[2])
    if isinstance(error, TransientError) and not any(sign in str(error) for sign in STEP_FAILED):
        raise error
    raise FileProblem(f"the Dockerfile does not build:\n{_end_of_log(built)}")


async def _set_up(image: str, script: str, name: str, *, limit_s: float) -> None:
    """Build an image called `name`: `image`, with what `script` does to it."""
    # In a file, because the log repeats each command, and a long script would push out why it failed.
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, "minicomb-setup.sh").write_text(script)
        Path(folder, "Dockerfile").write_text(
            f"FROM {image}\nUSER 0\nCOPY minicomb-setup.sh /\n"
            # As one stream. With two, an error can come before what was printed earlier, and not be at the end.
            "RUN bash /minicomb-setup.sh 2>&1 && rm /minicomb-setup.sh\n"
        )
        built = await _docker("build", "--tag", name, folder, limit_s=limit_s)
    if built.exit_code:
        raise TransientError(f"the setup of the sandbox failed:\n{_end_of_log(built)}")


def _pack(source: Path, target: str, archive: IO[bytes]) -> None:
    """Write `source` to `archive` under the name `target`, to be unpacked in `/`.

    Unpacked in `target` itself, Docker would refuse links that lead out of it.
    """

    def owned_by_root(member: tarfile.TarInfo) -> tarfile.TarInfo:
        member.uid = member.gid = 0
        member.uname = member.gname = ""
        return member

    with tarfile.open(fileobj=archive, mode="w") as tar:
        tar.add(source.resolve(), target.strip("/"), filter=owned_by_root)
    archive.seek(0)


def _unpack(archive: IO[bytes], target: Path) -> None:
    """Replace `target` with the folder in `archive`.

    An agent chose what is in it, and still nothing is written outside `target`: everything has to be new, and in a
    folder that was made here, so never behind a link.
    """
    if target.is_symlink():
        target.unlink()
    elif target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    folders = {PurePosixPath()}

    def place(name: str) -> Path:
        path = PurePosixPath(name)
        if path.parent not in folders:
            raise MinicombError(f"the files of the sandbox have {name}, but not its folder")
        return target / path

    archive.seek(0)
    try:
        with tarfile.open(fileobj=archive, mode="r:") as tar:
            for member in tar:
                path = place(member.name)
                if path == target:
                    continue
                if member.isdir():
                    path.mkdir()
                    # We must be able to fill the folder now, and to remove it later.
                    path.chmod(member.mode & 0o777 | 0o700)
                    folders.add(PurePosixPath(member.name))
                elif member.issym():
                    path.symlink_to(member.linkname)
                elif member.islnk():
                    os.link(place(member.linkname), path, follow_symlinks=False)
                elif content := tar.extractfile(member):
                    with path.open("xb") as file:
                        shutil.copyfileobj(content, file)
                    path.chmod(member.mode & 0o777)
                    # `make` compares times.
                    os.utime(path, (member.mtime, member.mtime))
                # The rest are pipes and devices, which are not files to keep.
    except tarfile.TarError as error:
        raise TransientError(f"docker cp gave a broken archive: {error}") from error


async def _docker(
    *arguments: str,
    env: Mapping[str, str] | None = None,
    stdin: str | IO[bytes] | None = None,
    stdout: IO[bytes] | None = None,
    on_output: Callable[[str], None] | None = None,
    limit_s: float | None = LIMIT_S,
) -> ExecResult:
    """Run the `docker` command, and kill it when the call is cancelled."""
    try:
        process = await asyncio.create_subprocess_exec(
            "docker",
            *arguments,
            stdin=asyncio.subprocess.PIPE if isinstance(stdin, str) else stdin or asyncio.subprocess.DEVNULL,
            stdout=stdout or asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, **(env or {})},
            # Ctrl-C then reaches only minicomb, which needs `docker` to stop its sandboxes.
            start_new_session=True,
        )
    except FileNotFoundError:
        raise SettingsError(
            "there is no `docker` command; install Docker, or set `use` to another sandbox provider"
        ) from None
    try:
        async with asyncio.timeout(limit_s):
            _, output, errors = await asyncio.gather(
                _write(process.stdin, stdin if isinstance(stdin, str) else ""),
                _read(process.stdout, on_output),
                _read(process.stderr),
            )
            return ExecResult(await process.wait(), output, errors)
    except TimeoutError:
        raise TransientError(f"docker {arguments[0]} did not finish within {limit_s:g} seconds") from None
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)  # The group, because `docker build` starts another program.
            await process.wait()


async def _write(stream: asyncio.StreamWriter | None, text: str) -> None:
    if stream:
        with suppress(BrokenPipeError, ConnectionResetError):  # The command need not read all of it.
            stream.write(text.encode())
            await stream.drain()
        stream.close()


async def _read(stream: asyncio.StreamReader | None, on_text: Callable[[str], None] | None = None) -> str:
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    pieces: list[str] = []
    while stream:
        data = await stream.read(65536)
        # The decoder keeps the start of a character whose end has not arrived.
        if piece := decoder.decode(data, final=not data):
            pieces.append(piece)
            if on_text:
                on_text(piece)
        if not data:
            break
    return "".join(pieces)


async def _checked(*arguments: str, limit_s: float = LIMIT_S) -> None:
    result = await _docker(*arguments, limit_s=limit_s)
    if result.exit_code:
        raise _error(_said(result))


def _end_of_log(built: ExecResult) -> str:
    log = _said(built)
    return log if len(log) <= LOG_END else "...\n" + log[-LOG_END:].partition("\n")[2]


def _said(result: ExecResult) -> str:
    return (result.stdout + result.stderr).strip()


def _error(said: str) -> MinicombError:
    passing = any(sign in said.lower() for sign in PASSING)
    return (TransientError if passing else MinicombError)(f"docker: {said.strip().removeprefix('docker: ')}")


async def _to_the_end[T](work: Coroutine[Any, Any, T]) -> T:
    """Wait for `work` to end, however often this is cancelled, and pass the cancellation on afterwards."""
    task = asyncio.create_task(work)
    cancelled = False
    while not task.done():
        try:
            await asyncio.wait([task])
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        task.exception()  # Python logs an exception that nobody looked at.
        raise asyncio.CancelledError
    return task.result()
