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
import signal
import tarfile
import tempfile
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import IO
from uuid import uuid4

from minicomb.archive import add, unpack
from minicomb.errors import FileProblem, MinicombError, SandboxEnded, SaveGone, SettingsError, TransientError
from minicomb.protocols import ExecResult, Sandbox, SandboxSpec
from minicomb.waiting import in_thread, to_the_end

LIMIT_S = 120
"""How long Docker may take over something that is usually quick. The rest may take as long as the sandbox lives."""

PROCESSES = 4096
"""How many processes a container may have, so that one that starts them without end does not stop this machine."""

MACHINE = (
    *("--cap-add", "SYS_ADMIN", "--cap-add", "NET_ADMIN", "--cap-add", "SYS_RESOURCE", "--cap-add", "SYS_PTRACE"),
    *("--security-opt", "seccomp=unconfined", "--security-opt", "apparmor=unconfined"),
    *("--sysctl", "net.ipv4.ip_forward=1", "--pids-limit", str(8 * PROCESSES)),
    *("--cgroupns", "private", "--no-healthcheck"),
)
"""What a container may do that is the machine of an item: mount file systems, make networks and control groups, set
limits and enter boxes. Without `SYS_PTRACE`, one command in a hundred cannot enter its box. Docker's seccomp would
refuse `pivot_root`, and its AppArmor the mounts. The views get none of these rights, and `on_machine.py` refuses them
the calls to Linux that Docker's seccomp is there for. With the private namespace, the control groups of others cannot
be reached, also not with a mount."""

ANSWER_S = 30
"""How long Docker may take to answer before a run starts, when nothing else would end the wait."""

SANDBOX = "minicomb.sandbox"
"""The label of a container that has the ID of its sandbox. A container that never got its name has none."""

LABEL = "minicomb.save"
"""The label of a volume, with the time when minicomb made it. Minicomb removes no volume without it."""

UNTIL = "until"
"""The file in a volume that says when its last save expires, by the clock of the computer that has Docker."""

CLEAN_S = 10
"""How long after its beginning the first save of a run may begin to remove one more old volume. The next run goes on
with the others."""

MADE = re.compile(r"(minicomb-[0-9a-f]{32}) (\d+)")
"""The name and the label of a volume that minicomb made."""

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

NO_DOCKER = (
    "there is no `docker` command; install Docker, or set `use` in the table of the sandbox, usually "
    "`[sandbox.default]`, to another provider, such as `modal` or `sail`"
)

STEP_FAILED = ("did not complete successfully", "returned a non-zero code")
"""What Docker's two builders say when a command in the Dockerfile fails."""

NOT_FOUND = re.compile(r'(exit|non-zero) code: 127\b|exec: "/bin/sh"')
"""What Docker's two builders say when the image lacks a program, such as bash, or cannot run it. That stays so."""

FAILED = re.compile(r"^#(\d+) ERROR: ", re.MULTILINE)
"""How BuildKit says in its log which step failed."""

# The first process of a container. When it ends, so does everything else, and Docker removes the container. That needs
# no minicomb. It ignores SIGTERM, so an agent that runs `pkill sleep` keeps its sandbox. $0 is when it ends, in seconds
# since 1970, because a restart runs this again.
LIVE = "trap '' TERM; exec sleep $(($0 - $(date +%s)))"

VARIABLE = "MINICOMB_ENV_"
"""What the names of a command's variables begin with on their way to RUN. The `docker` command gets them too, and HOME
or DOCKER_HOST would change what that does."""

# Reads a command up to a NUL and runs it. What follows is the command's own input. As an argument, a command could not
# be longer than ARGUMENT, and one with `pkill -f` would find its own text in the list of processes and kill itself.
# This is one line, so that bash counts the lines of the command from 1 in its messages.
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

# Makes $0 an empty folder. A folder that exists stays, because it may be the working folder of a running process.
EMPTY = """
shopt -s dotglob nullglob
[[ -d $0 && ! -L $0 ]] || rm -rf -- "$0"
mkdir -p -- "$0" || exit
entries=("$0"/*)
# In parts, because the names of all could be too long for one `rm`.
for ((i = 0; i < ${#entries[@]}; i += 1000)); do rm -rf -- "${entries[@]:i:1000}" || exit; done
"""


# Docker mounts these files, and a view shows only the file system that `/` is on. A container has only its own control
# groups, but may not write there.
PREPARE = """
for file in /etc/resolv.conf /etc/hosts /etc/hostname; do
    text=$(< $file)
    umount $file
    echo "$text" > $file
done
while read -r _ place kind _; do
    [[ $kind != cgroup* ]] || mount -o remount,bind,rw "$place"
done < /proc/mounts
"""


class DockerProvider:
    saves_in_place = True
    is_here = True

    def __init__(self) -> None:
        self._cpus: int | SettingsError | None = None
        """How many CPUs Docker has, or why it does not say. It is asked only once, because a run must not stand still
        for this, and later Docker may just be restarting."""
        self._asking = asyncio.Lock()
        self._has_cleaned = False

    async def check(self, spec: SandboxSpec) -> None:
        _check_network(spec)
        if spec.privileged:
            raise SettingsError("docker cannot give an agent the rights of `privileged`; use `modal` or `sail`")
        async with self._asking:
            if self._cpus is None:
                self._cpus = await _count_cpus()
        if isinstance(self._cpus, SettingsError):
            raise self._cpus
        if spec.cpus > self._cpus:
            raise SettingsError(f"docker has {self._cpus} CPUs, and `cpus` asks for {spec.cpus:g}")

    async def create(self, spec: SandboxSpec) -> Sandbox:
        _check_network(spec)
        name = f"minicomb-{uuid4().hex}"
        image = name if spec.build else spec.image
        if not image:
            raise ValueError("a sandbox needs an image or a folder with a Dockerfile")
        sandbox = DockerMachine(name, spec, self._clean) if spec.kept else DockerSandbox(name, spec)
        try:
            if spec.build:
                await _build(spec.build, name, limit_s=spec.lifetime_s)
            elif (await _docker("image", "inspect", image)).exit_code:
                await _checked("pull", "--quiet", image, limit_s=spec.lifetime_s)
            if spec.setup:
                await _set_up(image, spec.setup, name + SET_UP, limit_s=spec.lifetime_s)
                image = name + SET_UP
            # This ends even when it is cancelled, so that `stop` finds the container.
            await to_the_end(sandbox.start(image))
            shell = await _docker("exec", sandbox.container, "bash", "-c", ":")
            if shell.exit_code:
                kind = FileProblem if spec.build else MinicombError
                raise kind(f"the image cannot be a sandbox, because bash does not run in it: {_said(shell)}")
            await sandbox.prepare()
        except BaseException:
            with suppress(MinicombError):
                await sandbox.stop()
            raise
        return sandbox

    async def stop(self, id: str) -> None:
        await to_the_end(_remove(id))

    async def forget(self, saved: str) -> None:
        with suppress(SaveGone):
            if await _label_of(volume := _volume(saved)):
                await _docker("volume", "rm", "--force", volume)  # It fails while a container has it.

    async def _clean(self, image: str, keep_s: float) -> None:
        """Remove what expired, once. Which volumes are not even that old, their labels say."""
        if self._has_cleaned:
            return
        self._has_cleaned = True
        with suppress(MinicombError, TimeoutError, ValueError):
            async with asyncio.timeout(CLEAN_S):
                listed = await _checked("volume", "ls", "--format", f'{{{{.Name}}}} {{{{.Label "{LABEL}"}}}}')
                made = [found.groups() for line in listed.stdout.splitlines() if (found := MADE.fullmatch(line))]
                now = datetime.fromisoformat((await _checked("info", "--format", "{{.SystemTime}}")).stdout.strip())
                for name in (name for name, at in made if int(at) + keep_s < now.timestamp()):
                    with suppress(MinicombError, OSError, ValueError):  # What nobody can read stays.
                        await to_the_end(_remove_if_old(name, image, now.timestamp()))


class DockerSandbox:
    """One container. The images that were built for it have the same name, and that name with SET_UP."""

    def __init__(self, name: str, spec: SandboxSpec) -> None:
        self.id = name
        self.container = ""
        """The ID that Docker gave it."""
        self._spec = spec
        self._variables = _variables(spec.env)
        self._restarting = asyncio.Lock()
        """Held during a restart, because a container looks as if it had ended in the middle of one."""

    async def start(self, image: str) -> None:
        if saved := self._spec.saved:  # The container that wrote it may still run, so this one only reads.
            await _check_volume(_volume(saved))
            return await self._run(image, "--volume", f"{saved}:ro,nocopy")
        await self._run(image)

    async def prepare(self) -> None:
        """Do what the container needs before its first command."""

    async def _run(self, image: str, *options: str, name: str | None = None) -> None:
        spec, ends_at = self._spec, math.ceil(time.time() + self._spec.lifetime_s)
        started = await _checked(
            *("run", "--detach", "--rm", "--init", "--pull", "never"),
            *("--name", name or self.id, "--label", f"{SANDBOX}={self.id}", "--user", "0"),
            *("--cpus", f"{spec.cpus:g}", "--memory", f"{spec.memory_mb}m", "--pids-limit", str(PROCESSES)),
            *(() if spec.network else ("--network", "none")),
            *(*options, "--entrypoint", "sh", image, "-c", LIVE, str(ends_at)),
        )
        self.container = started.stdout.strip()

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
        output: list[str] = []
        errors: list[str] = []

        def receive(text: str) -> None:
            output.append(text)
            if on_output:
                on_output(text)

        async with self._restarting:
            pass
        # When `docker exec` is killed, what it started goes on. Docker can end that only with the whole container, and
        # also drops what it had not started yet.
        try:
            async with asyncio.timeout(timeout_s):
                result = await _docker(
                    *("exec", "--interactive", *options, self.container, "bash", "-c", RUN),
                    env=variables,
                    stdin=f"{command}\0{stdin or ''}",
                    on_output=receive,
                    on_error=errors.append,
                    limit_s=None,
                )
        except TimeoutError:
            await self._end_all()
            return ExecResult(124, "".join(output), "".join(errors))
        except BaseException:
            with suppress(MinicombError):
                await self._end_all()
            raise
        if result.exit_code:
            await self._check_running()
        return result

    async def upload(self, source: Path, target: str) -> None:
        _check_absolute(target)
        with tempfile.TemporaryFile() as archive:
            await in_thread(_pack, source, target, archive)
            # To the end, because it would go on after a cancellation and delete what the next upload brings.
            await self._check(await to_the_end(_docker("exec", self.container, "bash", "-c", EMPTY, target)))
            limit_s = self._spec.lifetime_s
            await self._check(await _docker("cp", "-", f"{self.container}:/", stdin=archive, limit_s=limit_s))

    async def download(self, source: str, target: Path) -> None:
        _check_absolute(source)
        with tempfile.TemporaryFile() as archive:
            copied = await _docker(
                "cp", f"{self.container}:{source}/.", "-", stdout=archive, limit_s=self._spec.lifetime_s
            )
            if any(sign in copied.stderr.lower() for sign in ("could not find the file", "not a directory")):
                await self._check_running()
                raise FileProblem(f"the sandbox has no folder {source}")
            await self._check(copied)
            try:
                await in_thread(unpack, archive, target)
            except tarfile.TarError as error:
                raise TransientError(f"docker cp gave a broken archive: {error}") from error

    async def save(self, folder: str, keep_s: float) -> str:
        raise MinicombError("docker cannot save a sandbox")

    async def _end_all(self) -> None:
        # To the end, because a container that is stopped and not started again would look like one that has ended.
        await self._check(await to_the_end(self._restart()))

    async def _restart(self) -> ExecResult:
        async with self._restarting:
            return await _docker("restart", "-t", "0", self.container)

    async def stop(self) -> None:
        await to_the_end(_remove(self.id))

    async def _check(self, result: ExecResult) -> None:
        """Raise when a part of a copy failed."""
        if result.exit_code:
            await self._check_running()
            raise _error(_said(result))

    async def _check_running(self) -> None:
        """Tell a call that failed from a sandbox that ended, because Docker may give only an exit code for both."""
        async with self._restarting:
            state = await _docker("container", "inspect", "--format", "{{.State.Running}}", self.container)
        if state.stdout.strip() != "true":
            reason = state.stderr.strip() or "its lifetime_s may be too short"
            raise SandboxEnded(f"the sandbox has ended: {reason}")


class DockerMachine(DockerSandbox):
    """The container that is the machine of an item, which keeps its files in a volume. The volume is also the save,
    because it stays when the container is gone. A save is `volume:folder`, and the volume changes after it too. So only
    one container may write to it, the one with the name of the volume."""

    def __init__(self, name: str, spec: SandboxSpec, clean: Callable[[str, float], Awaitable[None]]) -> None:
        super().__init__(name, spec)
        self._clean = clean
        self._image = ""
        self._is_saved = bool(spec.saved)
        self._save = spec.saved or f"{name}:{spec.kept}"

    async def start(self, image: str) -> None:
        self._image, volume = image, _volume(self._save)
        if self._is_saved:
            await _check_volume(volume)
        else:
            await _checked("volume", "create", "--label", f"{LABEL}={time.time():.0f}", volume)
        try:
            await self._run(image, *MACHINE, "--volume", f"{self._save}:nocopy", name=volume)
        except TransientError:
            raise
        except MinicombError as error:
            if "is already in use by container" in str(error):
                raise TransientError(
                    f"docker: another container called {volume} has the files of this item; if no run is at work, "
                    "remove it with `docker rm --force`"
                ) from None
            raise _refused(error) from error
        if not await _label_of(volume):  # Somebody has just removed it, and Docker made an empty one.
            self._is_saved = False
            raise SaveGone(f"docker has no volume {volume} any more")

    async def prepare(self) -> None:
        prepared = await _docker("exec", self.container, "bash", "-ec", PREPARE)
        if prepared.exit_code:
            raise _refused(_error(_said(prepared)))
        if not self._is_saved:  # If nothing ever saves it, this says when nobody needs it any more.
            await self._keep(self._spec.lifetime_s)

    async def save(self, folder: str, keep_s: float) -> str:
        await self._clean(self._image, keep_s)
        await self._keep(keep_s)
        self._is_saved = True
        return self._save

    async def _keep(self, keep_s: float) -> None:
        folder = self._save.partition(":")[2]
        noted = await self.exec(
            f"cd {folder} && now=$(date +%s) && [[ $now =~ ^[0-9]{{10}}$ ]] && "
            f"echo $((now + {math.ceil(keep_s) + 1})) > {UNTIL}.new && sync {UNTIL}.new && "
            f"mv {UNTIL}.new {UNTIL} && sync ."
        )
        if noted.exit_code:
            raise _error(_said(noted))

    async def _end_all(self) -> None:
        """Nothing, because it would end what all other views run. What is left of a command that was cut off ends with
        the box of its view."""

    async def stop(self) -> None:
        await super().stop()
        if not self._is_saved:
            await _docker("volume", "rm", "--force", _volume(self._save))


def _refused(error: MinicombError) -> SettingsError:
    return SettingsError(
        f"{error}\nThe container of an item needs Linux 6.8 or newer, and rights that this Docker may not give; "
        "docs/setup/sandboxes/docker.md says which"
    )


def _volume(save: str) -> str:
    return save.partition(":")[0]


async def _remove_if_old(name: str, image: str, now: float) -> None:
    """Remove a volume if its last save has expired. Meanwhile nobody can begin to write to it, because a container that
    never runs has the name that this needs. Another one only lets Docker read the file, so no image sees the volume."""
    holding = await _docker("create", "--pull", "never", "--name", name, image, "true")
    if holding.exit_code:
        return  # Somebody works with it.
    containers = [holding.stdout.strip()]
    try:
        await _check_volume(name)
        volume = ("--volume", f"{name}:/volume:ro,nocopy")
        looking = await _checked("create", "--pull", "never", "--name", f"{name}-look", *volume, image, "true")
        containers.append(looking.stdout.strip())
        with tempfile.TemporaryDirectory() as folder:
            await _checked("cp", f"{containers[1]}:/volume/{UNTIL}", folder)
            file = Path(folder, UNTIL)
            until = file.read_text().strip() if file.is_file() and file.stat().st_size < 20 else ""
        await _checked("rm", "--volumes", containers[1])
        del containers[1]
        if re.fullmatch(r"\d{10}", until) and int(until) < now:
            await _checked("volume", "rm", name)
    finally:
        await _docker("rm", "--volumes", *containers)


async def _check_volume(name: str) -> None:
    """Raise `SaveGone` when there is no such volume, and refuse one that only looks like it."""
    if not await _label_of(name):
        raise MinicombError(
            f"docker's volume {name} lacks the label {LABEL}=SECONDS, so minicomb did not make it. If you brought it "
            "back yourself, make it again with that label, or remove it to start the item from nothing"
        )


async def _label_of(name: str) -> str:
    """When minicomb made this volume, in seconds since 1970, or nothing if somebody else did."""
    found = await _docker("volume", "inspect", "--format", f'{{{{index .Labels "{LABEL}"}}}}', name)
    if found.exit_code:
        if found.stderr.rstrip().endswith(f"get {name}: no such volume"):
            raise SaveGone(f"docker has no volume {name}")
        raise _error(_said(found))
    label = found.stdout.strip()
    return label if MADE.fullmatch(f"{name} {label}") else ""


async def _remove(name: str) -> None:
    """Remove the container of a sandbox, and the images that were built for it."""
    found = await _checked("ps", "--all", "--quiet", "--filter", f"label={SANDBOX}={name}")
    for container in found.stdout.split():
        removed = await _docker("rm", "--force", "--volumes", container)
        said = removed.stderr.lower()
        if removed.exit_code and "no such container" not in said and "already in progress" not in said:
            raise _error(_said(removed))
    # Fails for those that were never built. While another sandbox has the same image, only these names of it go.
    await _docker("image", "rm", name, name + SET_UP)


def _variables(env: Mapping[str, str]) -> dict[str, str]:
    """`env` with the names that RUN expects."""
    for name, value in env.items():
        if not (name.isascii() and name.isidentifier()) or OF_BASH.fullmatch(name):
            raise ValueError(f'a command cannot get an environment variable called "{name}", because of bash')
        if len(f"{VARIABLE}{name}={value}".encode()) >= ARGUMENT:
            raise ValueError(f"the environment variable {name} is longer than 128 KB; pass it as `stdin` or in a file")
    return {f"{VARIABLE}{name}": value for name, value in env.items()}


def _check_network(spec: SandboxSpec) -> None:
    if spec.reachable and not spec.network:
        raise SettingsError(
            f"docker cannot open a closed network for {', '.join(spec.reachable)} alone; set `network = true`, or "
            "use another sandbox provider, such as `modal`"
        )


async def _count_cpus() -> int | SettingsError:
    try:
        asked = await _docker("info", "--format", "{{.NCPU}}", limit_s=ANSWER_S)
    except MinicombError as error:
        return SettingsError(str(error))
    # Docker 26 says 0 when nothing answers it.
    return int(asked.stdout.strip() or 0) or SettingsError(f"docker: {asked.stderr.strip()}")


def _check_absolute(folder: str) -> None:
    if not folder.startswith("/"):
        raise ValueError(f'the path of a folder in a sandbox has to be absolute, and "{folder}" is not')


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
        kind = MinicombError if NOT_FOUND.search(_said(built)) else TransientError
        raise kind(f"the setup of the sandbox failed:\n{_end_of_log(built)}")


def _pack(source: Path, target: str, archive: IO[bytes]) -> None:
    """Write `source` to `archive` under the name `target`, to be unpacked in `/`.

    Unpacked in `target` itself, Docker would refuse links that lead out of it.
    """
    with tarfile.open(fileobj=archive, mode="w") as tar:
        add(tar, source.resolve(), target.strip("/"))
    archive.seek(0)


async def _docker(
    *arguments: str,
    env: Mapping[str, str] | None = None,
    stdin: str | IO[bytes] | None = None,
    stdout: IO[bytes] | None = None,
    on_output: Callable[[str], None] | None = None,
    on_error: Callable[[str], None] | None = None,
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
        raise SettingsError(NO_DOCKER) from None
    try:
        async with asyncio.timeout(limit_s):
            _, output, errors = await asyncio.gather(
                _write(process.stdin, stdin if isinstance(stdin, str) else ""),
                _read(process.stdout, on_output),
                _read(process.stderr, on_error),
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


async def _checked(*arguments: str, limit_s: float = LIMIT_S) -> ExecResult:
    result = await _docker(*arguments, limit_s=limit_s)
    if result.exit_code:
        raise _error(_said(result))
    return result


def _end_of_log(built: ExecResult) -> str:
    """What the step that failed printed, and Docker's reason. A terminal has room only for the beginning, so what the
    log has before that may not be there."""
    log = _said(built)
    if failed := FAILED.search(log):
        log = "\n".join(re.findall(rf"^#{failed[1]} (?:\d+\.\d+ |(?=\[|resolve |ERROR: ))(.*)$", log, re.MULTILINE))
    return log if len(log) <= LOG_END else "...\n" + log[-LOG_END:].partition("\n")[2]


def _said(result: ExecResult) -> str:
    return (result.stdout + result.stderr).strip()


def _error(said: str) -> MinicombError:
    passing = any(sign in said.lower() for sign in PASSING)
    return (TransientError if passing else MinicombError)(f"docker: {said.strip().removeprefix('docker: ')}")
