"""A history whose machine can get lost, for tests that have no machine.

To the engine, `FakeMachine` behaves like `Layers`: what no save holds is gone with the machine, and then nothing on it
answers any more. Underneath, `Copies` does the work, because a real machine has to mount file systems.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable, Coroutine, Mapping, Sequence
from pathlib import Path
from typing import Any

from minicomb.engine import copies
from minicomb.engine.history import Change, CommitId, Committed, File, Reading, View, ViewSpec, new_id
from minicomb.engine.home import History
from minicomb.engine.trees import Tree
from minicomb.patterns import Patterns
from minicomb.protocols import ExecResult, SandboxProvider
from tests.support import fakes


def history_for(provider: SandboxProvider) -> type[FakeMachine]:
    """Stands in for the function of this name in `minicomb.engine.item`."""
    return FakeMachine


class FakeMachine:
    """The history of one item.

    Its commits lie on the machine from the moment when it starts, which is when something first has to run on it. From
    then on, a commit outlives the machine only if a save holds it. The world can hold the saves back.
    """

    def __init__(
        self,
        *,
        folder: Path,
        saved: str | None,
        on_saved: Callable[[str, float], None],
        on_lost: Callable[[str], None],
        **others: Any,
    ) -> None:
        self._copies = History(copies.Copies, folder=folder, saved=None, on_saved=_ignore, on_lost=self.lose, **others)
        self._on_saved = on_saved
        self._on_lost = on_lost
        self._world = fakes.current
        self._world.machines.append(self)
        self._saves = self._world.folder / "saves"
        """What the provider keeps: for each save, the IDs of its commits. A process that dies leaves it behind."""
        self._saves.mkdir(exist_ok=True)
        self._at_home = f"home-{hashlib.sha256(str(folder).encode()).hexdigest()}"
        """The save that stands for what the item had in its record before its machine started."""
        self._saved = self._commits_in(self._at_home) | (self._commits_in(saved) if saved else set())
        self._commits = set(self._saved)
        self._started = False
        self._saving: asyncio.Task[None] | None = None
        self._lost, self._closed = asyncio.Event(), asyncio.Event()

    def lose(self, why: str = "it ended") -> None:
        """End the machine without a warning."""
        if self._lost.is_set() or self._closed.is_set():
            return
        self._lost.set()
        if self._saving:
            self._saving.cancel()
        self._on_lost(why)

    # What the engine calls

    async def begin(self, files: Path | None, id: CommitId) -> CommitId:
        return self._add(await self.on_machine(self._copies.begin(files, id)))

    async def has(self, commits: Sequence[CommitId]) -> Sequence[bool]:
        there = await self.on_machine(self._copies.has(commits))
        return [commit in self._commits and is_there for commit, is_there in zip(commits, there, strict=True)]

    async def files(self, at: CommitId, patterns: Patterns = None) -> Sequence[File]:
        self.need(at)
        return await self.on_machine(self._copies.files(at, patterns))

    async def digest(self, at: CommitId, patterns: Patterns = None) -> str:
        self.need(at)
        return await self.on_machine(self._copies.digest(at, patterns))

    async def read(self, at: CommitId, name: str) -> bytes:
        self.need(at)
        return await self.on_machine(self._copies.read(at, name))

    async def fetch(self, at: CommitId, patterns: Patterns, to: Path, folder: str = ".") -> None:
        self.need(at)
        await self.on_machine(self._copies.fetch(at, patterns, to, folder))

    async def tree(self, at: CommitId) -> Tree:
        self.need(at)
        return await self.on_machine(self._copies.tree(at))

    async def content(self, tree: Tree, file: File) -> bytes:
        return await self.on_machine(self._copies.content(tree, file))

    async def edit(self, tree: Tree, change: Change) -> dict[str, File]:
        return await self.on_machine(self._copies.edit(tree, change))

    def make(self, at: CommitId, tree: Tree, id: CommitId) -> Committed:
        self.need(at)
        return self.add_made(self._copies.make(at, tree, id))

    async def land(
        self,
        onto: CommitId,
        base: CommitId,
        end: CommitId,
        id: CommitId,
        *,
        only: Patterns = None,
        folder: str = ".",
    ) -> Committed:
        self.need(onto, base, end)
        return self.add_made(await self.on_machine(self._copies.land(onto, base, end, id, only=only, folder=folder)))

    async def open(self, at: CommitId, spec: ViewSpec) -> View:
        self.need(at, *(folder.commit for folder in spec.reading.values() if isinstance(folder, Reading)))
        self._started = True
        return _FakeView(self, await self.on_machine(self._copies.open(at, spec)))

    async def close(self) -> None:
        if self._saving and not self._lost.is_set():
            await self._saving
        self._closed.set()
        await self._copies.close()

    # For its views too

    async def on_machine[T](self, work: Coroutine[Any, Any, T]) -> T:
        """What `work` gives. If the machine is lost first, wait until the caller is cancelled or the history closed."""
        working, losing = asyncio.ensure_future(work), asyncio.ensure_future(self._lost.wait())
        try:
            await asyncio.wait({working, losing}, return_when=asyncio.FIRST_COMPLETED)
            if self._lost.is_set():
                await self._closed.wait()
                raise asyncio.CancelledError
            return working.result()
        finally:
            working.cancel()
            losing.cancel()
            await asyncio.gather(working, losing, return_exceptions=True)

    def need(self, *commits: CommitId) -> None:
        """Whoever uses a commit has to know that it is there. After a loss, `has` says so."""
        missing = set(commits) - self._commits
        assert not missing or self._lost.is_set(), f"nobody made these commits, or they were lost: {missing}"

    def add_made(self, committed: Committed) -> Committed:
        self._add(committed.commit)
        return committed

    # Saves

    def _add(self, commit: CommitId) -> CommitId:
        self._commits.add(commit)
        if not self._started:
            self._saved = set(self._commits)
            self._write(self._at_home)
        elif self._saving is None or self._saving.done():
            self._saving = asyncio.create_task(self._save())
        return commit

    async def _save(self) -> None:
        """Save until there is nothing new. There is one save at a time."""
        while self._saved != self._commits:
            commits = set(self._commits)
            await asyncio.sleep(0)
            await self._world.may_save.wait()
            self._saved = commits
            save = new_id()
            self._write(save)
            self._on_saved(save, 0.0)

    def _write(self, save: str) -> None:
        new = self._saves / f".{save}"  # A process that dies while it writes leaves no half save, as with a provider.
        new.write_text(json.dumps(sorted(self._saved)))
        new.replace(self._saves / save)

    def _commits_in(self, save: str) -> set[CommitId]:
        file = self._saves / save
        return set(json.loads(file.read_text())) if file.exists() else set()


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
        return await self._machine.on_machine(running)

    async def commit(self, id: CommitId) -> Committed:
        return self._machine.add_made(await self._machine.on_machine(self._view.commit(id)))

    async def move(self, to: CommitId) -> None:
        self._machine.need(to)
        await self._machine.on_machine(self._view.move(to))

    async def close(self) -> None:
        await self._view.close()


def _ignore(save: str, seconds: float) -> None:
    """`Copies` keeps everything on this computer, so its saves say nothing about the machine."""
