"""A machine that can get lost, for tests that have none.

To the engine, `FakeMachine` behaves like `Layers`: the views are on the machine, and so are the contents that turns
made there. What no save has is gone with the machine, and then nothing on it answers any more. Its disk is a folder,
and its views are those of `Copies`, because a real machine has to mount file systems.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Collection, Mapping
from functools import partial
from typing import Any

from minicomb.engine.copies import Copies
from minicomb.engine.history import CommitId, Committed, File, Reading, View, ViewSpec, new_id
from minicomb.engine.home import History, Home
from minicomb.engine.store import Store
from minicomb.errors import SaveGone, TransientError
from minicomb.protocols import ExecResult, SandboxProvider
from tests.support import fakes


def history_for(provider: SandboxProvider) -> Callable[..., History]:
    """Stands in for the function of this name in `minicomb.engine.item`."""
    return partial(History, FakeMachine)


class FakeMachine:
    """The views of one item, on a machine that starts when the first of them opens. The world can hold the saves
    back."""

    def __init__(self, home: Home, *, saved: str | None, on_saved: Callable[[str, float], None], **others: Any) -> None:
        self.home = home
        self._on_saved = on_saved
        self.on_machine = others["on_machine"]
        self._world = fakes.current
        self._world.machines.append(self)
        self._disk = Home(
            self._world.folder / "disks" / new_id(), home.secrets, home.repeat, lambda why: self.lose(why), False
        )
        self._copies = Copies(self._disk, saved=None, on_saved=_ignore, **others)
        self._saves = self._world.folder / "saves"
        """What the provider keeps: for each save, the IDs of its commits. A process that dies leaves it behind."""
        self._saves.mkdir(exist_ok=True)
        self._safe = Store(self._world.folder / "saved")
        """The contents and tables of all saves."""
        for folder in ("commits", "data", "work"):
            (self._safe.folder / folder).mkdir(parents=True, exist_ok=True)
        self._start = saved
        self._saved, self._commits = set[CommitId](), set[CommitId]()
        self._saving: asyncio.Task[None] | None = None
        self._losing: asyncio.Task[None] | None = None

    def lose(self, why: str = "it ended") -> None:
        """End the machine without a warning."""
        if not self.home.is_over:
            if self._saving:
                self._saving.cancel()
            self._losing = asyncio.create_task(self.home.lose(TransientError(why)))

    # What the history calls

    async def holds(self) -> Collection[CommitId]:
        if (start := self._start) and not self._commits:
            self._start = None
            try:
                self._saved = set(json.loads((self._saves / start).read_text()))
            except FileNotFoundError:
                raise SaveGone(f"no save {start}") from None
            self._commits = set(self._saved)
        return self._commits

    async def bring(self, files: Collection[File]) -> None:
        for file in files:
            self.home.brought.keep(self._place(file), file.hash)

    async def open(self, at: CommitId, spec: ViewSpec) -> View:
        for commit in (at, *(files.commit for files in spec.reading.values() if isinstance(files, Reading))):
            self.give(commit)
        return _FakeView(self, await self._copies.open(at, spec))

    async def close(self) -> Collection[CommitId]:
        if self._saving and not self.home.lost.is_set():
            await self._saving
        await self._copies.close()
        await self._disk.close()
        return self._saved

    # For its views too

    def give(self, commit: CommitId) -> None:
        """See to it that the machine has a commit. Its contents may be anywhere, but not nowhere."""
        for id in self.home.store.line(commit):
            for file in self.home.store.read(id)[1].values():
                if file and self._disk.store.lacks(file):
                    self._disk.store.keep(self._place(file), file.hash)
            self._disk.store.add(id, self.home.store.commit(id))
            self._add(id)

    def made(self, committed: Committed) -> Committed:
        if not self.home.store.has(committed.commit):
            self.home.store.add(committed.commit, self._disk.store.commit(committed.commit))
        self._add(committed.commit)
        return committed

    def _place(self, file: File) -> Any:
        found = next((store for store in (self._disk.store, self._safe) if not store.lacks(file)), None)
        assert found or not self.home.missing([file]), f"the content of {file.name} is lost, and nobody noticed"
        return found.place(file.hash) if found else self.home.place(file)

    # Saves

    def _add(self, commit: CommitId) -> None:
        self._commits.add(commit)
        if self._commits != self._saved and (self._saving is None or self._saving.done()):
            self._saving = asyncio.create_task(self._save())

    async def _save(self) -> None:
        """Save until there is nothing new. There is one save at a time."""
        while self._saved != self._commits:
            commits = set(self._commits)
            await asyncio.sleep(0)
            await self._world.may_save.wait()
            for id in commits - self._saved:
                for file in self._disk.store.read(id)[1].values():
                    if file and self._safe.lacks(file):
                        self._safe.keep(self._place(file), file.hash)
            save, self._saved = new_id(), commits
            new = self._saves / f".{save}"  # A process that dies while it writes leaves no half save.
            new.write_text(json.dumps(sorted(commits)))
            new.replace(self._saves / save)
            self._on_saved(save, 0.0)


class _FakeView:
    """A view on the machine, which gives no more answer when the machine is lost."""

    def __init__(self, machine: FakeMachine, view: View) -> None:
        self._machine = machine
        self._view = view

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
        running = self._view.exec(command, cwd=cwd, env=env, stdin=stdin, timeout_s=timeout_s, on_output=on_output)
        return await self._machine.home.do(running)

    async def commit(self, id: CommitId) -> Committed:
        return self._machine.made(await self._machine.home.do(self._view.commit(id)))

    async def move(self, to: CommitId) -> None:
        self._machine.give(to)
        await self._machine.home.do(self._view.move(to))

    async def close(self) -> None:
        await self._view.close()


def _ignore(save: str, seconds: float) -> None:
    """`Copies` saves nothing."""
