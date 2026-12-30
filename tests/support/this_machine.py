"""A sandbox provider for the tests of what needs a machine of its own: `ThisMachine` runs everything on this one.

Its sandboxes are folders, each with a box of its own for its processes. What they run is root here, mounts file systems
and makes networks. So it is only for a machine that nobody needs afterwards, and that says so with
`MINICOMB_THROWAWAY=1`.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import os
import re
import shutil
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import uuid4

from minicomb.engine import layers
from minicomb.errors import SaveGone
from minicomb.protocols import SandboxSpec, TurnEvent
from tests.support import fakes

layers.QUIET_S = layers.SAVE_PAUSE = 0
"""Tests take a machine away right after a turn, and here a save holds nothing up."""
SAVED = ("commits", "safe.json", "first.json", "settings.json")


def is_ready() -> bool:
    """Whether this machine may be used. Then it has what a history needs, so that no test is skipped unnoticed."""
    if os.environ.get("MINICOMB_THROWAWAY") != "1":
        return False
    if os.geteuid():
        raise RuntimeError("MINICOMB_THROWAWAY=1 needs root")
    with Path("/run/minicomb-tests").open("w") as lock:  # Several runs of pytest may begin at once.
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not Path("/usr/local/lib/minicomb/crun").exists():
            subprocess.run(["bash", "-c", layers.SETUP], check=True)
    return True


class ThisMachine:
    mounts = True
    saves = True

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._running: dict[str, OneFolder] = {}

    async def create(self, spec: SandboxSpec) -> OneFolder:
        if spec.saved and not (self._folder / "saves" / spec.saved).exists():
            raise SaveGone(f"there is no save {spec.saved}")
        sandbox = OneFolder(self._folder / uuid4().hex, self._folder / "saves", spec)
        sandbox.place.mkdir(parents=True)
        if spec.saved:
            await _run("cp", "-a", f"{self._folder}/saves/{spec.saved}/.", str(sandbox.place))
        self._running[sandbox.id] = sandbox
        return sandbox

    async def stop(self, id: str) -> None:
        if sandbox := self._running.pop(id, None):
            await sandbox.stop()
        else:  # It ended with the process that had started it.
            await asyncio.to_thread(shutil.rmtree, self._folder / id, ignore_errors=True)

    async def forget(self, saved: str) -> None:
        await asyncio.to_thread(shutil.rmtree, self._folder / "saves" / saved, ignore_errors=True)


class OneFolder(fakes.FakeSandbox):
    """A sandbox whose `/mc` is a folder here, `place`."""

    names = ("mc",)

    def __init__(self, folder: Path, saves: Path, spec: SandboxSpec) -> None:
        super().__init__(spec, folder)
        self.place = folder / "mc"
        self._saves = saves

    async def save(self, folder: str, keep_s: float) -> str:
        self._check_running()
        saved = uuid4().hex
        (self._saves / saved).mkdir(parents=True)
        # While it copies, commits come and go. A real save is of one moment, and so better than this.
        there = [str(self._local(folder) / name) for name in SAVED if (self._local(folder) / name).exists()]
        await _run("cp", "-a", *there, str(self._saves / saved))
        self._check_running()
        return saved

    async def restart(self) -> None:
        raise NotImplementedError("its provider has `mounts`")

    def _cut_off(self, command: asyncio.subprocess.Process) -> None:
        """End only this command, because the turns of others run here too."""
        fakes.kill(command)


async def _run(*command: str) -> None:
    process = await asyncio.create_subprocess_exec(*command, stderr=subprocess.DEVNULL)
    await process.wait()


# For the worlds of the tests. `World.settings` names these two.


class WorldMachines(ThisMachine):
    """The machines of the world of a test, which can break them."""

    def __init__(self, **options: Any) -> None:
        self._world = fakes.current
        super().__init__(self._world.folder / "machines")

    async def create(self, spec: SandboxSpec) -> OneFolder:
        await asyncio.sleep(0)
        if self._world.sandbox_errors:
            raise self._world.sandbox_errors.pop(0)
        sandbox = await super().create(spec)
        self._world.sandboxes.append(sandbox)
        save = sandbox.save

        async def save_when_allowed(folder: str, keep_s: float) -> str:
            await self._world.may_save.wait()
            return await save(folder, keep_s)

        sandbox.save = save_when_allowed
        return sandbox


class Harness(fakes.FakeHarness):
    """The script of an agent edits the files in the box of the turn. A box shows them only to its own processes, so
    the way there leads through one of those."""

    run = f"readlink /proc/self/ns/mnt\n{fakes.FakeHarness.run}"

    async def read(self, output: AsyncIterator[str]) -> AsyncIterator[TurnEvent]:
        files, model, *folders = [await anext(output) for _ in range(5)]
        process = next(path.parents[1] for path in Path("/proc").glob("[0-9]*/ns/mnt") if _leads_to(path, files))
        view = re.search(r"/views/(\w+)", (process / "mountinfo").read_text())
        assert view
        box = self._world.folder / "boxes" / view[1]
        box.parent.mkdir(exist_ok=True)
        box.unlink(missing_ok=True)
        box.symlink_to(process / "root")

        async def lines() -> AsyncIterator[str]:
            for line in (model, *(f"{box}{folder}" for folder in folders)):
                yield line
            async for line in output:
                yield line

        try:
            async for event in super().read(lines()):
                yield event
        except OSError:
            if any(sandbox.stopped for sandbox in self._world.sandboxes):  # And with it the files of the box.
                async for _ in output:  # What happens now, the command of the turn says.
                    pass
            raise


def _leads_to(link: Path, target: str) -> bool:
    with contextlib.suppress(OSError):  # Processes come and go.
        return os.readlink(link) == target
    return False
