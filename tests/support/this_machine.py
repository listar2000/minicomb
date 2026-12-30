"""A sandbox provider for the tests of what needs a machine of its own: `ThisMachine` runs everything on this one.

Its sandboxes are folders, and each has a history of its own. What they run is root here, mounts file systems and makes
networks. So it is only for a machine that nobody needs afterwards, and that says so with `MINICOMB_THROWAWAY=1`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import signal
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from uuid import uuid4

from minicomb.engine import layers
from minicomb.errors import FileProblem, SandboxEnded, SaveGone
from minicomb.folders import copy_folder
from minicomb.protocols import ExecResult, SandboxSpec

COMMAND = 'IFS= read -rd "" command; eval "$command"'
SAVED = ("commits", "safe.json", "first.json", "settings.json")


def is_ready() -> bool:
    """Whether this machine may be used, and has what a history needs."""
    if os.environ.get("MINICOMB_THROWAWAY") != "1" or os.geteuid():
        return False
    subprocess.run(["bash", "-c", layers.SETUP], check=True)
    return True


class ThisMachine:
    mounts = True
    saves = True

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._running: dict[str, OneFolder] = {}

    async def create(self, spec: SandboxSpec) -> OneFolder:
        sandbox = OneFolder(self._folder / uuid4().hex, self._folder / "saves", spec.env)
        sandbox.place.mkdir(parents=True)
        if spec.saved:
            if not (self._folder / "saves" / spec.saved).exists():
                raise SaveGone(f"there is no save {spec.saved}")
            await _run("cp", "-a", f"{self._folder}/saves/{spec.saved}/.", str(sandbox.place))
        self._running[sandbox.id] = sandbox
        return sandbox

    async def stop(self, id: str) -> None:
        if sandbox := self._running.pop(id, None):
            await sandbox.stop()

    async def forget(self, saved: str) -> None:
        await asyncio.to_thread(shutil.rmtree, self._folder / "saves" / saved, ignore_errors=True)


class OneFolder:
    """A sandbox whose `/mc` is a folder here, `place`."""

    def __init__(self, folder: Path, saves: Path, env: Mapping[str, str]) -> None:
        self.id = folder.name
        self.place = folder / "mc"
        self._saves = saves
        self._env = env
        self._commands: set[asyncio.subprocess.Process] = set()
        self._has_ended = False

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
        self._check()
        process = await asyncio.create_subprocess_exec(
            *("bash", "-c", COMMAND),
            cwd=cwd or "/",
            env={"PATH": os.environ["PATH"], "HOME": "/root", **self._env, **(env or {})},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        self._commands.add(process)
        assert process.stdin and process.stdout and process.stderr
        output: tuple[list[str], list[str]] = ([], [])
        readers = [
            asyncio.create_task(_read(process.stdout, output[0].append, on_output)),
            asyncio.create_task(_read(process.stderr, output[1].append, None)),
        ]
        try:
            with contextlib.suppress(ConnectionError):
                process.stdin.write(f"{command.replace('/mc/', f'{self.place}/')}\0{stdin or ''}".encode())
                await process.stdin.drain()
                process.stdin.close()
            exit_code = await asyncio.wait_for(process.wait(), timeout_s)
        except TimeoutError:
            exit_code = 124
        finally:
            await self._end(process)
            # Something in the background may hold the output open.
            await asyncio.wait(readers, timeout=0.2)
            for reader in readers:
                reader.cancel()
        self._check()
        return ExecResult(exit_code if exit_code >= 0 else 128 - exit_code, *map("".join, output))

    async def upload(self, source: Path, target: str) -> None:
        self._check()
        place = self._at(target)
        shutil.rmtree(place, ignore_errors=True)
        place.mkdir(parents=True)
        await asyncio.to_thread(copy_folder, source, place)

    async def download(self, source: str, target: Path) -> None:
        self._check()
        if not self._at(source).is_dir():
            raise FileProblem(f"the sandbox has no folder {source}")
        await asyncio.to_thread(copy_folder, self._at(source), target)

    async def save(self, folder: str, keep_s: float) -> str:
        self._check()
        saved = uuid4().hex
        (self._saves / saved).mkdir(parents=True)
        # While it copies, commits come and go. A real save is of one moment, and so better than this.
        there = [str(self._at(folder) / name) for name in SAVED if (self._at(folder) / name).exists()]
        await _run("cp", "-a", *there, str(self._saves / saved))
        self._check()
        return saved

    async def stop(self) -> None:
        if self._has_ended:
            return
        self._has_ended = True
        for process in list(self._commands):
            await self._end(process)
        for view in (self.place / "views").glob("*/view.json"):
            network = json.loads(view.read_text())["network"]
            crun = ("/usr/local/lib/minicomb/crun", "--cgroup-manager=cgroupfs", f"--root={self.place}/run/crun")
            await _run(*crun, "delete", "--force", view.parent.name)
            await _run("ip", "netns", "del", network)
        await asyncio.to_thread(shutil.rmtree, self.place.parent, ignore_errors=True)

    def _at(self, folder: str) -> Path:
        assert folder == "/mc" or folder.startswith("/mc/")
        return self.place / folder[len("/mc/") :]

    def _check(self) -> None:
        if self._has_ended:
            raise SandboxEnded("the machine has ended")

    async def _end(self, process: asyncio.subprocess.Process) -> None:
        """End a command, if it has not ended by itself. What it started is in its session."""
        if process.returncode is None:
            os.killpg(process.pid, signal.SIGKILL)
            await process.wait()
        self._commands.discard(process)


async def _read(output: asyncio.StreamReader, *receivers: Callable[[str], object] | None) -> None:
    while piece := await output.read(1 << 16):
        for receive in receivers:
            if receive:
                receive(piece.decode(errors="replace"))


async def _run(*command: str) -> None:
    process = await asyncio.create_subprocess_exec(*command, stderr=subprocess.DEVNULL)
    await process.wait()
