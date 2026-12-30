"""A machine on this computer, for the tests of what needs root on a Linux of its own: `LocalMachines` is a sandbox
provider that has `mounts` and `saves`.

A machine is a set of namespaces over a copy-on-write view of this computer's disk, so what runs in it changes nothing
here. It has no way to the internet. It needs root here and a Linux with control groups (version 2).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from uuid import uuid4

from minicomb.errors import FileProblem, MinicombError, SandboxEnded, SaveGone
from minicomb.folders import copy_folder
from minicomb.protocols import ExecResult, SandboxSpec

GROUPS = Path("/sys/fs/cgroup")

START = """
set -e
echo 0 > /sys/fs/cgroup/$2/cgroup.procs
exec unshare --cgroup bash -c '
set -e
cd "$1"
mount --make-rprivate /
mount -t overlay overlay -o "lowerdir=/,upperdir=$1/disk,workdir=$1/work" root
mkdir -p root/mc
mount --bind mc root/mc
mount -t proc proc root/proc
mount -t sysfs sysfs root/sys
mount -t cgroup2 cgroup2 root/sys/fs/cgroup
mount --rbind /dev root/dev
mkdir root/sys/fs/cgroup/exec
echo 0 > root/sys/fs/cgroup/exec/cgroup.procs
cd root
pivot_root . .
umount -l .
ip link set lo up
echo ready
exec sleep infinity > /dev/null
' bash "$1"
"""
"""Makes the machine with the folder $1 and the control group $2."""

RUN = 'echo 0 > "$1/cgroup.procs"; shift; exec "$@"'
COMMAND = 'cd "$1"; IFS= read -rd "" command; eval "$command"'


def is_possible() -> bool:
    return os.geteuid() == 0 and (GROUPS / "cgroup.controllers").exists() and bool(shutil.which("iptables"))


class LocalMachines:
    """Keeps its machines and saves in `folder`, which has to be on a disk that can be the upper part of OverlayFS."""

    mounts = True
    saves = True

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        (folder / "machines").mkdir(parents=True)
        (folder / "saves").mkdir()
        self.running: dict[str, LocalMachine] = {}

    async def create(self, spec: SandboxSpec) -> LocalMachine:
        id = f"minicomb-test-{uuid4().hex[:12]}"
        folder = self._folder / "machines" / id
        for name in ("disk", "work", "root"):
            (folder / name).mkdir(parents=True)
        if not spec.saved:
            (folder / "mc").mkdir()
        elif (save := self._folder / "saves" / spec.saved).exists():
            await _run("cp", "-a", str(save), str(folder / "mc"))
        else:
            raise SaveGone(f"there is no save {spec.saved}")
        (GROUPS / id).mkdir()
        holder = await asyncio.create_subprocess_exec(
            *("unshare", "--mount", "--net", "--pid", "--ipc", "--uts", "--fork", "--kill-child"),
            *("bash", "-c", START, "bash", str(folder), id),
            stdout=asyncio.subprocess.PIPE,
        )
        assert holder.stdout
        if await holder.stdout.readline() != b"ready\n":
            raise MinicombError("the machine did not start")
        machine = LocalMachine(id, folder, self._folder / "saves", holder, spec.env)
        self.running[id] = machine
        return machine

    async def stop(self, id: str) -> None:
        if machine := self.running.pop(id, None):
            await machine.stop()

    async def forget(self, saved: str) -> None:
        shutil.rmtree(self._folder / "saves" / saved, ignore_errors=True)


class LocalMachine:
    def __init__(
        self, id: str, folder: Path, saves: Path, holder: asyncio.subprocess.Process, env: Mapping[str, str]
    ) -> None:
        self.id = id
        self._folder = folder
        self._saves = saves
        self._holder = holder
        self._env = env
        self._first = (GROUPS / id / "exec" / "cgroup.procs").read_text().split()[0]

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
        self._check_running()
        group = GROUPS / self.id / f"exec-{uuid4().hex}"
        group.mkdir()
        enter = ["nsenter", "-t", self._first, "-m", "-n", "-p", "-i", "-u", "-C"]
        process = await asyncio.create_subprocess_exec(
            *("bash", "-c", RUN, "bash", str(group), *enter, "bash", "-c", COMMAND, "bash", cwd or "/"),
            env={
                "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                "HOME": "/root",
                **self._env,
                **(env or {}),
            },
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert process.stdin and process.stdout and process.stderr
        parts: tuple[list[str], list[str]] = ([], [])
        readers = [
            asyncio.create_task(_read(process.stdout, parts[0].append, on_output)),
            asyncio.create_task(_read(process.stderr, parts[1].append, None)),
        ]
        try:
            with contextlib.suppress(ConnectionError):
                process.stdin.write(f"{command}\0{stdin or ''}".encode())
                await process.stdin.drain()
                process.stdin.close()
            exit_code = await asyncio.wait_for(process.wait(), timeout_s)
            exit_code = exit_code if exit_code >= 0 else 128 - exit_code
        except TimeoutError:
            exit_code = 124
        finally:
            if process.returncode is None:
                self._kill(group)
                await process.wait()
            # Something in the background may hold the output open.
            await asyncio.wait(readers, timeout=0.2)
            for reader in readers:
                reader.cancel()
            with contextlib.suppress(OSError):
                group.rmdir()
        self._check_running()
        return ExecResult(exit_code, "".join(parts[0]), "".join(parts[1]))

    async def upload(self, source: Path, target: str) -> None:
        self._check_running()
        place = self._place(target)
        shutil.rmtree(place, ignore_errors=True)
        place.mkdir(parents=True)
        await asyncio.to_thread(copy_folder, source, place)

    async def download(self, source: str, target: Path) -> None:
        self._check_running()
        if not self._place(source).is_dir():
            raise FileProblem(f"the sandbox has no folder {source}")
        await asyncio.to_thread(copy_folder, self._place(source), target)

    async def save(self, folder: str, keep_s: float) -> str:
        self._check_running()
        saved = uuid4().hex
        # While it copies, files come and go. A real save is of one moment, and so better than this.
        await _run("cp", "-a", str(self._place(folder)), str(self._saves / saved), check=False)
        self._check_running()
        return saved

    async def stop(self) -> None:
        group = GROUPS / self.id
        if group.exists():
            self._kill(group)
            await self._holder.wait()
            for each in sorted(group.glob("**/"), key=lambda path: len(path.parts), reverse=True):
                await _removed(each)
            await asyncio.to_thread(shutil.rmtree, self._folder)

    def _place(self, folder: str) -> Path:
        """Where a folder of the machine is here. Only what is in `/mc` can be copied."""
        assert folder == "/mc" or folder.startswith("/mc/")
        return self._folder / folder[1:]

    def _check_running(self) -> None:
        if self._holder.returncode is not None:
            raise SandboxEnded("the machine has ended")

    def _kill(self, group: Path) -> None:
        with contextlib.suppress(OSError):
            (group / "cgroup.kill").write_text("1")


async def _read(output: asyncio.StreamReader, *receivers: Callable[[str], object] | None) -> None:
    while piece := await output.read(1 << 16):
        for receive in receivers:
            if receive:
                receive(piece.decode(errors="replace"))


async def _run(*command: str, check: bool = True) -> None:
    process = await asyncio.create_subprocess_exec(*command, stderr=subprocess.DEVNULL)
    if await process.wait() and check:
        raise MinicombError(f"{command[0]} failed")


async def _removed(group: Path) -> None:
    """A control group can be removed a moment after its last process has ended."""
    for _ in range(200):
        try:
            return group.rmdir()
        except FileNotFoundError:
            return
        except OSError:
            await asyncio.sleep(0.01)
