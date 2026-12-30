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
import tempfile
from collections.abc import AsyncIterator, Callable, Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

from minicomb.engine import layers
from minicomb.errors import FileProblem, SandboxEnded, SaveGone
from minicomb.folders import copy_folder
from minicomb.protocols import ExecResult, SandboxSpec, TurnEvent
from tests.support import fakes
from tests.support.box import Box

COMMAND = 'IFS= read -rd "" command; eval "$command"'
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
        sandbox = OneFolder(self._folder / uuid4().hex, self._folder / "saves", spec.env)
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


class OneFolder:
    """A sandbox whose `/mc` is a folder here, `place`."""

    def __init__(self, folder: Path, saves: Path, env: Mapping[str, str]) -> None:
        self.id = folder.name
        self.place = folder / "mc"
        self.stopped = False
        self._saves = saves
        self._env = env
        self._box = Box()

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
        outputs = _Output(on_output), _Output(None)
        process = None
        try:
            # All of its input is in a file. With a pipe, a start that is cancelled can wait for ever in Python 3.12.
            with tempfile.TemporaryFile() as given:
                given.write(f"{command.replace('/mc/', f'{self.place}/')}\0{stdin or ''}".encode())
                given.seek(0)
                process = await asyncio.create_subprocess_exec(
                    *self._box.join(Path(cwd or "/"), "bash", "-c", COMMAND),
                    env={"PATH": os.environ["PATH"], "HOME": "/root", **self._env, **(env or {})},
                    stdin=given,
                    stdout=outputs[0].end,
                    stderr=outputs[1].end,
                )
            async with asyncio.timeout(timeout_s):
                while process.returncode is None:
                    await asyncio.sleep(0.002)
        finally:
            if process and process.returncode is None:
                process.kill()
            texts = [output.close() for output in outputs]
        self._check()
        code = process.returncode
        return ExecResult(code if code >= 0 else 128 - code, *texts)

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

    async def restart(self) -> None:
        raise NotImplementedError("its provider has `mounts`")

    async def stop(self) -> None:
        self.lose()
        await asyncio.to_thread(shutil.rmtree, self.place.parent, ignore_errors=True)

    def lose(self) -> None:
        """End it without a warning, as a platform may."""
        self.stopped = True
        self._box.end()

    def _at(self, folder: str) -> Path:
        assert folder == "/mc" or folder.startswith("/mc/")
        return self.place / folder[len("/mc/") :]

    def _check(self) -> None:
        if self.stopped:
            raise SandboxEnded("the machine has ended")


class _Output:
    """What a command writes to `end`. It has all of it once the command has ended, although what the command left
    running may hold `end` open."""

    def __init__(self, receive: Callable[[str], None] | None) -> None:
        self._from, self.end = os.pipe()
        os.set_blocking(self._from, False)
        self._receive = receive
        self._pieces: list[bytes] = []
        self._loop = asyncio.get_running_loop()
        self._loop.add_reader(self._from, self._read)

    def _read(self) -> bool:
        with contextlib.suppress(BlockingIOError):
            if piece := os.read(self._from, 1 << 16):
                self._pieces.append(piece)
                if self._receive:
                    self._receive(piece.decode(errors="replace"))
                return True
        return False

    def close(self) -> str:
        while self._read():
            pass
        self._loop.remove_reader(self._from)
        os.close(self._from)
        os.close(self.end)
        return b"".join(self._pieces).decode(errors="replace")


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
