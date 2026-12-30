"""The history of an item as plain folders on this computer, with a sandbox of its own for each view.

It is the simple one of the two: a commit is a folder that anybody can look into, the files are copied into a sandbox
before a turn, and back after it. In between, the sandbox is restarted, which ends all that the turn left running.
docs/dev/history.md has the rules that hold for both.
"""

from __future__ import annotations

import asyncio
import base64
import os
import shutil
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractContextManager, suppress
from pathlib import Path
from typing import NoReturn

from minicomb.engine import trees
from minicomb.engine.history import (
    Change,
    CommitId,
    Committed,
    File,
    Reading,
    ViewSpec,
)
from minicomb.engine.plain import PlainCommits, Source, lay_out
from minicomb.engine.secrets import Secrets
from minicomb.engine.trees import Tree
from minicomb.engine.waiting import Repeat, in_thread, to_the_end
from minicomb.errors import FileProblem, MinicombError, SettingsError, TransientError
from minicomb.patterns import Patterns, covers
from minicomb.protocols import READING, WORKSPACE, ExecResult, Sandbox, SandboxProvider, SandboxSpec


class Copies:
    """A `History` whose commits are plain folders in `folder`, and whose views each have a sandbox of their own.

    It asks for no save, because the commits stay on this computer. So it has no use for `saved` and `on_saved`.
    """

    def __init__(
        self,
        *,
        folder: Path,
        provider: SandboxProvider,
        spec: Callable[[str], SandboxSpec],
        secrets: Secrets,
        repeat: Repeat,
        saved: str | None,
        on_machine: Callable[[str, bool], None],
        on_start: Callable[[str | None], AbstractContextManager[None]],
        on_saved: Callable[[str, Sequence[CommitId], float], None],
        on_lost: Callable[[str], None],
    ) -> None:
        self.commits = PlainCommits(folder, secrets)
        self.repeat = repeat
        self._provider = provider
        self._spec = spec
        self._on_machine = on_machine
        self._on_start = on_start
        self._on_lost = on_lost
        self.is_lost = False
        self._closed = asyncio.Event()
        self._views: set[_View] = set()

    async def begin(self, files: Path | None, id: CommitId) -> CommitId:
        return await self.unless_lost(self.commits.begin(files, id))

    async def has(self, commits: Sequence[CommitId]) -> Sequence[bool]:
        return await self.unless_lost(self.commits.has(commits))

    async def files(self, at: CommitId, patterns: Patterns = None) -> Sequence[File]:
        return await self.unless_lost(self.commits.files(at, patterns))

    async def digest(self, at: CommitId, patterns: Patterns = None) -> str:
        return await self.unless_lost(self.commits.digest(at, patterns))

    async def read(self, at: CommitId, name: str) -> bytes:
        return await self.unless_lost(self.commits.read(at, name))

    async def fetch(self, at: CommitId, patterns: Patterns, to: Path, folder: str = ".") -> None:
        await self.unless_lost(self.commits.fetch(at, patterns, to, folder))

    async def change(self, at: CommitId, changes: Sequence[Change], id: CommitId) -> None:
        await self.unless_lost(self.commits.change(at, changes, id))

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
        return await self.unless_lost(self.commits.land(onto, base, end, id, only=only, folder=folder))

    async def open(self, at: CommitId, spec: ViewSpec) -> _View:
        return await self.unless_lost(self._open(at, spec))

    async def close(self) -> None:
        self._closed.set()
        await asyncio.gather(*(view.close() for view in [*self._views]))

    async def _open(self, at: CommitId, spec: ViewSpec) -> _View:
        tree = await in_thread(self.commits.tree, at)
        if any(way in tree for way in (*trees.around(spec.folder), spec.folder)):
            raise FileProblem(f"{spec.folder} is not a folder")
        try:
            with self._on_start(None):
                sandbox = await self.repeat(lambda: self._provider.create(self._spec(spec.sandbox)))
        except FileProblem as problem:  # It is about the settings, and no agent can change those.
            raise SettingsError(f"sandbox.{spec.sandbox}: `build` does not build: {problem.reason}") from problem
        self._on_machine(sandbox.id, True)
        view = _View(self, sandbox, at, spec)
        self._views.add(view)
        try:
            await view.bring_reading()
            if self._closed.is_set():
                raise asyncio.CancelledError
        except BaseException:
            await view.close()
            raise
        return view

    async def unless_lost[T](self, work: Awaitable[T]) -> T:
        """What `work` gives, unless a sandbox of this history is lost before it ends (F4)."""
        try:
            result = await work
        except Exception:
            if not self.is_lost:
                raise
        else:
            if not self.is_lost:
                return result
        return await self._wait_for_the_end()

    async def reach[T](self, operation: Callable[[], Awaitable[T]]) -> T:
        """Await something about a sandbox that may be repeated. If that does not help, the sandbox is lost."""
        try:
            return await self.repeat(operation)
        except TransientError as error:
            if not self.is_lost and not self._closed.is_set():
                self.is_lost = True
                self._on_lost(str(error))
        return await self._wait_for_the_end()

    async def stop(self, view: _View, sandbox: Sandbox) -> None:
        """Stop the sandbox of a view, however often this is cancelled meanwhile, because it costs money."""

        async def stop() -> None:
            try:
                async with asyncio.timeout(_LIMIT_S):
                    await sandbox.stop()
            except TimeoutError as error:
                raise TransientError(f"a sandbox did not stop within {_LIMIT_S} seconds") from error

        async def stop_or_leave() -> None:
            with suppress(TransientError):  # Then the record goes on naming it.
                await self.repeat(stop)
                self._on_machine(sandbox.id, False)

        await to_the_end(stop_or_leave())
        self._views.discard(view)

    async def _wait_for_the_end(self) -> NoReturn:
        await self._closed.wait()
        raise asyncio.CancelledError


_LIMIT_S = 60
"""How long it may take to stop a sandbox, or to end what a turn left running."""

_NO_FILES = "find . ! -type f ! -type d ! -type l"
"""Finds pipes, sockets and devices, which a copy cannot have."""

_LIST_NO_FILES = f"""\
if [ -L {WORKSPACE} ] || [ ! -d {WORKSPACE} ]; then rm -rf {WORKSPACE}; mkdir {WORKSPACE}; fi
cd {WORKSPACE} && {_NO_FILES} -print0 | base64"""
"""A turn may have removed the folder, or put a link there."""


class _View:
    """A commit in a sandbox of its own."""

    def __init__(self, history: Copies, sandbox: Sandbox, at: CommitId, spec: ViewSpec) -> None:
        self._history = history
        self._commits = history.commits
        self._sandbox = sandbox
        self._spec = spec
        self._at = at
        self._has_begun = False
        """Whether a command ran since the last commit, so that there is a turn to end."""
        self._running = 0
        """How many commands did not return yet."""
        self._beside: Source = self._commits.folder(), {}
        """What the turns before left beside the commit (W3)."""
        self._no_files: set[str] = set()
        """What this turn left that is no file, folder or link. It is noted before it is removed, because whoever asks
        for the end of a turn may be cut off, and ask again."""
        self._answer: tuple[CommitId, Committed] | None = None
        self._lock = asyncio.Lock()
        self._is_closed = False

    async def bring_reading(self) -> None:
        for name, files in self._spec.reading.items():
            if isinstance(files, Reading):
                source = await in_thread(self._commits.source, files.commit)
                await self._upload(trees.inside(source[1], files.folder), [source], f"{READING}/{name}")
            else:
                await self._history.reach(lambda f=files, n=name: self._sandbox.upload(f, f"{READING}/{n}"))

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
        async with self._lock:
            if self._is_closed:
                raise MinicombError("this view is closed")
            if not self._has_begun:
                source = await in_thread(self._commits.source, self._at)
                files = {**self._shown(source[1]), **self._beside[1]}
                await self._upload(files, [source, self._beside], WORKSPACE)
                self._has_begun = True
        variables = {**self._spec.env, **(env or {})}
        run = self._sandbox.exec(
            command, cwd=cwd or WORKSPACE, env=variables, stdin=stdin, timeout_s=timeout_s, on_output=on_output
        )
        began = time.monotonic()
        try:
            ran = await self._history.unless_lost(self._count(run))
        except asyncio.CancelledError:
            await to_the_end(self._cut_off())
            raise
        except TransientError:
            # The turn may be sent again, but only if the sandbox is still there. With the lock, because it cannot be
            # reached while it restarts.
            async with self._lock:
                if not self._is_closed:
                    await self._history.reach(lambda: self._sandbox.exec("true", timeout_s=_LIMIT_S))
            raise
        # A command may also end with 124 by itself.
        if ran.exit_code == 124 and timeout_s is not None and time.monotonic() - began >= timeout_s:
            await self._cut_off()
        return ran

    async def commit(self, id: CommitId) -> Committed:
        return await self._history.unless_lost(self._commit(id))

    async def move(self, to: CommitId) -> None:
        async with self._lock:
            if self._has_begun:
                await self._history.reach(self._end_all)
            await self._show(to)

    async def close(self) -> None:
        if not self._is_closed:
            self._is_closed = True
            await self._history.stop(self, self._sandbox)
            async with self._lock:  # Somebody may still be at work in there.
                await in_thread(shutil.rmtree, self._beside[0], ignore_errors=True)

    async def _commit(self, id: CommitId) -> Committed:
        async with self._lock:
            if self._answer and self._answer[0] == id:
                return self._answer[1]
            if not self._has_begun:  # No command ran, so nothing changed.
                answer = Committed(self._at, left_out=trees.names_of(self._beside[1]))
            else:
                answer = await self._end_turn(id)
                await self._show(answer.commit)
            self._answer = id, answer
            return answer

    async def _show(self, at: CommitId) -> None:
        """Show this commit from the next turn on, with what can stay beside it (W8)."""
        shown = self._shown(await in_thread(self._commits.tree, at))
        folders = trees.folders_of(shown)
        beside = {
            name: file
            for name, file in self._beside[1].items()
            if name not in shown and name not in folders and not any(way in shown for way in trees.around(name))
        }
        self._at, self._has_begun, self._beside, self._no_files = at, False, (self._beside[0], beside), set()

    async def _count(self, run: Awaitable[ExecResult]) -> ExecResult:
        self._running += 1
        try:
            return await run
        finally:
            self._running -= 1

    async def _cut_off(self) -> None:
        """End all of the turn, because one of its commands took too long or was cancelled (W10)."""
        async with self._lock:
            if self._has_begun and not self._history.is_lost:
                await self._history.reach(self._end_all)

    async def _end_all(self) -> None:
        """End all that runs in the sandbox, also a command that was still on its way there."""
        if self._is_closed:  # Then the sandbox is stopped, and all ends with it.
            return
        try:
            async with asyncio.timeout(_LIMIT_S):
                await self._sandbox.restart()
                while self._running:
                    await asyncio.sleep(0.05)
                    await self._sandbox.restart()
        except TimeoutError as error:
            raise TransientError(f"what a turn left running did not end within {_LIMIT_S} seconds") from error

    async def _end_turn(self, id: CommitId) -> Committed:
        await self._history.reach(self._end_all)
        found = await self._history.reach(lambda: self._sandbox.exec(_LIST_NO_FILES, timeout_s=_LIMIT_S))
        if found.exit_code:
            raise MinicombError(f"what a turn left in {WORKSPACE} could not be listed: {found.stderr[-500:]}")
        self._no_files |= {os.fsdecode(name)[2:] for name in base64.b64decode(found.stdout).split(b"\0")[:-1]}
        if self._no_files:
            await self._history.reach(
                lambda: self._sandbox.exec(f"{_NO_FILES} -delete", cwd=WORKSPACE, timeout_s=_LIMIT_S)
            )
        folder = self._commits.folder()
        try:
            await self._history.reach(lambda: self._sandbox.download(WORKSPACE, folder))
            answer, beside = await in_thread(self._sort, folder, id)
        except BaseException:
            await in_thread(shutil.rmtree, folder, ignore_errors=True)
            raise
        before, self._beside = self._beside[0], (folder, beside)
        await in_thread(shutil.rmtree, before, ignore_errors=True)
        return answer

    def _sort(self, folder: Path, id: CommitId) -> tuple[Committed, Tree]:
        """Make the commit of a turn that left these files (W1 to W7), and say what stays beside it."""
        turn, commit = self._commits.take_in(folder), self._commits.source(self._at)
        base, writes = trees.inside(commit[1], self._spec.folder), self._spec.writes
        shown = self._shown(commit[1])
        kept = {name: file for name, file in base.items() if not covers(writes, name)}
        folders = trees.folders_of(kept)
        new: dict[str, File] = {}
        beside: dict[str, File] = {}
        for name, file in turn[1].items():
            has_room = name not in folders and not any(way in kept for way in trees.around(name))
            if covers(writes, name) and has_room:
                new[name] = file
            elif name not in shown:
                beside[name] = file
        result = kept | new
        changed = {name for name in base.keys() | result.keys() if base.get(name) != result.get(name)}
        put_back = {name for name in shown.keys() & kept.keys() if turn[1].get(name) != kept[name]}
        if changed:
            tree = dict(commit[1])
            trees.put(tree, self._spec.folder, result)
            self._commits.make(id, tree, [commit, turn])
        kinds = trees.kinds_of(changed, base, result)
        kinds |= {"put_back": put_back, "left_out": beside.keys() | (self._no_files - put_back)}
        return trees.committed(id if changed else self._at, kinds), beside

    def _shown(self, tree: Tree) -> dict[str, File]:
        """What this view shows of a commit (S1, S3)."""
        lists = (self._spec.sees, self._spec.writes, *self._spec.evidence)
        inside = trees.inside(tree, self._spec.folder)
        return {name: file for name, file in inside.items() if any(covers(each, name) for each in lists)}

    async def _upload(self, tree: Tree, sources: Sequence[Source], target: str) -> None:
        with self._commits.work() as work:
            await in_thread(lay_out, tree, sources, work / "files")
            await self._history.reach(lambda: self._sandbox.upload(work / "files", target))
