"""A history that is on one machine, with all views of the item.

A commit there is a folder with all its files. Those that did not change are the same files as in the commit before, so
it costs little. A view shows a commit through OverlayFS, so it opens at once, however large the workspace is.
`on_machine.py` does what has to be done there, one process for each question. This module knows which files a commit
has, so it decides here what a change or a landing makes. Contents come to this computer only when somebody reads them.
"""

from __future__ import annotations

import asyncio
import base64
import bisect
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, asynccontextmanager, contextmanager, suppress
from contextvars import Context, copy_context
from dataclasses import dataclass, replace
from graphlib import TopologicalSorter
from pathlib import Path
from typing import Any, NoReturn

from minicomb import patterns as patterns_module
from minicomb.engine import trees
from minicomb.engine.history import (
    KEPT_S,
    Change,
    CommitId,
    Committed,
    Copy,
    File,
    Reading,
    ViewSpec,
    new_id,
)
from minicomb.engine.plain import PlainCommits, Source
from minicomb.engine.secrets import Secrets
from minicomb.engine.trees import Tree
from minicomb.engine.waiting import Repeat, in_thread, to_the_end
from minicomb.errors import FileProblem, MinicombError, SandboxEnded, SaveGone, SettingsError, TransientError
from minicomb.folders import content_of, copy_folder, files_and_links, new_folder
from minicomb.patterns import Patterns
from minicomb.protocols import WORKSPACE, ExecResult, Sandbox, SandboxProvider, SandboxSpec

PLACE = "/mc"
"""The folder on the machine that holds everything."""

SETUP = """\
lacks_tools() {
    for tool in python3 ip iptables curl fusermount3; do command -v $tool > /dev/null || return 0; done
    return 1
}
if lacks_tools && command -v apt-get > /dev/null; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq || exit 1
    apt-get install -y -qq --no-install-recommends python3 iproute2 iptables curl ca-certificates fuse3 || exit 1
fi
case $(uname -m) in
    x86_64) name=amd64 hash=647c77b65c8b2c43eb463eebda3959d9efc24e2aac3a8ac440dd2c75b12ec811 ;;
    aarch64) name=arm64 hash=4e5aa1ae3ad2f665f4d33d4305bf371ae7e2e83c7d73335f5e296d6ee34e8fca ;;
esac
if ! lacks_tools; then
    folder=/usr/local/lib/minicomb
    mkdir -p $folder
    curl -fsSL --retry 5 -o $folder/crun.$$ \\
        https://github.com/containers/crun/releases/download/1.32/crun-1.32-linux-$name-disable-systemd || exit 1
    echo "$hash  $folder/crun.$$" | sha256sum -c > /dev/null || exit 1
    chmod +x $folder/crun.$$
    id layerfs > /dev/null 2>&1 || useradd --system --no-create-home layerfs || exit 1
    grep -qx user_allow_other /etc/fuse.conf || echo user_allow_other >> /etc/fuse.conf
    if [ ! -e /opt/layerfs/current ]; then
        curl -fsSL --retry 5 -o /tmp/layerfs.sh \\
            https://raw.githubusercontent.com/Ephemeral-AI-Lab/layerfs/v2.0.1/install.sh || exit 1
        sh /tmp/layerfs.sh --version v2.0.1 --prefix /opt/layerfs || exit 1
    fi
    mv $folder/crun.$$ $folder/crun  # Whoever finds it there can use it.
fi
"""
"""Installs what the machine needs beside its image. `crun` makes and ends the box of each turn. Where something cannot
be installed, `_Machine.prepare` says so."""

HELPER = f"""exec python3 -X utf8 -S -E -c '
import sys
sys.path.insert(0, "{PLACE}/helper")
import on_machine
on_machine.main()'"""
CHECK_PYTHON = "python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))'"

PIECE = 1 << 20
"""How many bytes of contents go along with a question or an answer. More of them go as files."""
MOST_BESIDE = 500
"""How many files may come along when one of them is read."""
MOST_CHANGED = 2000
"""If a commit changes more files than this, the machine is asked for its files when somebody needs them."""
MOST_TREES = 8
"""Of how many commits all files are kept in memory."""
MOST_STEPS = 100
"""How many small commits are followed back to one whose files are known, before the machine is asked."""

ASK_LIMIT_S = 1800
KILL_LIMIT_S = 120
STOP_LIMIT_S = 60
LAST_SAVE_LIMIT_S = 120
QUIET_S = 2
"""A save begins when nothing was asked of the machine for this long. At some providers, whatever is asked during a save
waits for its end."""
SAVE_PAUSE = 9
"""And not before this many times as long as the last save took, so that saves take at most a tenth of the time."""
MOST_UNSAVED_S = 120
"""How long a save waits for that at most. When a machine is lost, this much work may have to be done again."""
LOST_LIMIT_S = 5
"""How long to try to stop a machine that is lost."""

type Delta = Mapping[str, File | None]
"""The files in which a commit differs from its parent. None means that the file is gone."""


@dataclass(frozen=True)
class _New:
    """A commit that a machine has, or has to make."""

    id: CommitId
    parent: CommitId | None
    changed: Delta
    sources: Mapping[str, tuple[CommitId, str]]
    """For some files, a commit that the machine has and a file in it with the same content."""


class _Ended(Exception):
    """A machine has ended, so nothing is to be repeated on it."""


class Layers:
    """A `History` on one machine, of a provider that has `mounts`.

    Until something has to run, the commits are plain folders in `folder`, and there is no machine. If one is lost,
    `on_lost` is called once with the reason, and every call waits until the history is closed. A new history with the
    same `folder`, and with `saved` as `on_saved` gave it last, then goes on with what that save has.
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
        self.secrets = secrets
        self._home = PlainCommits(folder, secrets)
        """The commits that are on this computer, because no machine has them yet."""
        self._provider = provider
        self._spec = spec
        self._repeat = repeat
        self._saved = saved
        self._on_machine = on_machine
        self._on_start = on_start
        self._on_saved = on_saved
        self._on_lost = on_lost
        self._context = copy_context()
        """Starting and saving the machine concern the whole item, and not the call that happens to need it."""

        self._machine: _Machine | None = None
        self._starting: asyncio.Task[None] | None = None
        self._saving: asyncio.Task[None] | None = None
        self._is_saved = True
        self._next_save = 0.0
        """When another save may begin."""
        self._ending = asyncio.Event()
        self._at_home = asyncio.Lock()
        """Held while something works with the commits at home, and while they go over to a machine (F7)."""
        self._lost = asyncio.Event()
        self._closed = asyncio.Event()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._made: dict[CommitId, asyncio.Task[Any]] = {}
        """What was asked for with each ID, so that it is done once (F6)."""

        self._commits: set[CommitId] = set()
        """All that the machine has."""
        self._first: dict[str, str] | None = None
        """The ID and the digest of the commit with which the item began."""
        self._deltas: dict[CommitId, tuple[CommitId, Delta]] = {}
        self._trees: dict[CommitId, Tree] = {}
        self._contents = new_folder()
        """What came from the machine, each content under its hash."""

    @property
    def machine(self) -> Sandbox | None:
        """The sandbox that has the commits, or None before something had to run."""
        return self._machine.sandbox if self._machine else None

    @property
    def is_over(self) -> bool:
        return self._lost.is_set() or self._closed.is_set()

    # As `History` says

    async def begin(self, files: Path | None, id: CommitId) -> CommitId:
        async def begin() -> CommitId:
            async with self._home_unless_machine() as home:
                if home:
                    first = await home.begin(files, id)
                    self._first = {"id": first, "digest": await home.digest(first)}
                    return first
            return await self._begin(files, id)

        return await self.once(id, begin)

    async def has(self, commits: Sequence[CommitId]) -> Sequence[bool]:
        async def has() -> Sequence[bool]:
            async with self._home_unless_machine() as home:
                if home:
                    return await home.has(commits)
            return [id in self._commits for id in commits]

        return await self.do(has())

    async def files(self, at: CommitId, patterns: Patterns = None) -> Sequence[File]:
        async def files() -> Sequence[File]:
            return await in_thread(trees.covered, await self._tree(at), patterns)

        return await self.do(files())

    async def digest(self, at: CommitId, patterns: Patterns = None) -> str:
        async def digest() -> str:
            tree = await self._tree(at)
            return await in_thread(lambda: trees.digest_of(trees.covered(tree, patterns)))

        return await self.do(digest())

    async def read(self, at: CommitId, name: str) -> bytes:
        async def read() -> bytes:
            async with self._home_unless_machine() as home:
                if home:
                    return await home.read(at, name)
            tree = await self._tree(at)
            file = trees.file_at(tree, name)
            if not self._content(file).exists():
                await self._bring(await self.running(), at, await in_thread(self._beside, tree, file))
            return await in_thread(self._content(file).read_bytes)

        return await self.do(read())

    async def fetch(self, at: CommitId, patterns: Patterns, to: Path, folder: str = ".") -> None:
        async def fetch() -> None:
            async with self._home_unless_machine() as home:
                if home:
                    return await home.fetch(at, patterns, to, folder)
            files = await in_thread(trees.fetched, await self._tree(at), patterns, folder)
            top = "" if folder == "." else f"{folder}/"
            await self._bring(await self.running(), at, [replace(file, name=top + file.name) for file in files])
            await in_thread(self._lay_out, files, to)

        await self.do(fetch())

    async def change(self, at: CommitId, changes: Sequence[Change], id: CommitId) -> None:
        async def change() -> None:
            async with self._home_unless_machine() as home:
                if home:
                    return await home.change(at, changes, id)
            others = {change.of for change in changes if isinstance(change, Copy) and change.of}
            known = {each: await self._tree(each) for each in (at, *others)}
            tree = dict(known[at])
            async with self._work() as work:
                given = await in_thread(self._home.apply, changes, tree, known.__getitem__, work)
                await self._commit(id, at, tree, known, given)

        await self.once(id, change)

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
        async def land() -> Committed:
            async with self._home_unless_machine() as home:
                if home:
                    return await home.land(onto, base, end, id, only=only, folder=folder)
            outer, before, inner = [await self._tree(each) for each in (onto, base, end)]
            landing = await in_thread(trees.land, outer, before, inner, only, folder)
            if not landing.kinds["changed"]:
                return trees.committed(onto, landing.kinds)
            if onto == base and landing.tree == inner:
                return trees.committed(end, landing.kinds)
            await self._commit(id, onto, landing.tree, {onto: outer, end: inner}, [])
            return trees.committed(id, landing.kinds)

        return await self.once(id, land)

    async def open(self, at: CommitId, spec: ViewSpec) -> _View:
        async def open() -> _View:
            await self.running()
            readings = await asyncio.gather(*map(self._reading, spec.reading.values()))
            reading = {name: (it.commit, it.folder) for name, it in zip(spec.reading, readings, strict=True)}
            shown = {"sees": spec.sees, "writes": spec.writes, "evidence": spec.evidence, "folder": spec.folder}
            # The rest is for the helper, and for what the provider itself runs there.
            memory_mb = self._spec("default").memory_mb * 7 // 8
            view = _View(self, at, spec.env)
            asked = {"at": at, **shown, "reading": reading, "memory_mb": memory_mb, "privileged": spec.privileged}
            await self.ask("open_view", view=view.id, spec=asked)
            return view

        return await self.do(open())

    async def close(self) -> None:
        if not self.is_over:
            # What was asked for may still be at work, although nobody waits for it any more.
            settling, lost = asyncio.create_task(self._settle()), asyncio.create_task(self._lost.wait())
            try:
                await asyncio.wait({settling, lost}, timeout=LAST_SAVE_LIMIT_S, return_when=asyncio.FIRST_COMPLETED)
            finally:
                settling.cancel()
                lost.cancel()
        if not self._closed.is_set():
            self._closed.set()
            await to_the_end(self._end())

    async def fetch_from_save(self, commit: CommitId, to: Path) -> bool:
        """For somebody who only wants the files of a commit: put them into the folder `to`, with a machine that is
        there just for this. Return False if the save does not have the commit, and raise `SaveGone` if there is no
        such save."""
        machine, state = await self._new_machine(self._spec("default"), self._saved)
        try:
            if commit not in state["commits"]:
                return False
            said = await self._reach(machine, lambda: machine.ask("list_files", commit=commit))
            files = trees.fetched(_tree_of(said["files"]), None, ".")
            await self._bring(machine, commit, files)
            await in_thread(self._lay_out, files, to)
            return True
        finally:
            await to_the_end(self._stop(machine))

    # Doing things on a machine that may get lost

    async def do[T](self, work: Coroutine[Any, Any, T], *, is_stopped: bool = False) -> T:
        """Await `work` in a task that `close` can end. When the call is cancelled, `work` goes on, unless `is_stopped`
        says that it ends too."""
        task = self._task(self._unless_lost(work))
        try:
            return await _result(task)
        except asyncio.CancelledError:
            if is_stopped:
                task.cancel()
                await to_the_end(_ended(task))
            raise

    async def once[T](self, id: CommitId, work: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """As `do`, for what makes the commit `id`. Asking again gives the same answer, unless it raised."""
        if id not in self._made:
            self._made[id] = self._task(self._unless_lost(work()))
        task = self._made[id]
        try:
            return await _result(task)
        except Exception:
            if self._made.get(id) is task:
                del self._made[id]
            raise

    async def ask(self, do: str, **arguments: Any) -> dict[str, Any]:
        """Ask the helper on the machine, which is started if there is none."""
        machine = await self.running()
        return await self._reach(machine, lambda: machine.ask(do, **arguments))

    async def lose(self, why: Exception) -> NoReturn:
        """The machine is lost. Say so, and wait until the history is closed (F4)."""
        if not self.is_over:
            self._lost.set()
            self._on_lost(str(why))
        await self._closed.wait()
        raise asyncio.CancelledError

    async def _unless_lost[T](self, work: Coroutine[Any, Any, T]) -> T:
        if self._closed.is_set():  # The next history with the same folder may be there already.
            work.close()
            raise asyncio.CancelledError
        try:
            result = await work
        except Exception:
            if not self.is_over:
                raise
        else:
            if not self.is_over:
                return result
        await self._closed.wait()
        raise asyncio.CancelledError

    async def _reach[T](self, machine: _Machine, operation: Callable[[], Awaitable[T]]) -> T:
        """Do something with a machine that may be repeated. If that does not help, the machine is lost."""

        async def once() -> T:
            try:
                return await operation()
            except SandboxEnded as error:
                raise _Ended(str(error)) from error

        try:
            return await self._repeat(once)
        except (_Ended, TransientError) as error:
            if machine is not self._machine:  # It is only being prepared, so nothing is lost with it.
                raise TransientError(str(error)) from error
            await self.lose(error)

    def _task[T](self, work: Coroutine[Any, Any, T], context: Context | None = None) -> asyncio.Task[T]:
        task = asyncio.create_task(work, context=context)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(lambda task: task.cancelled() or task.exception())  # Maybe nobody waits for it now.
        return task

    async def _settle(self) -> None:
        """Wait for the commits that are being made, and for the last save."""
        self._ending.set()
        if making := [task for task in self._made.values() if not task.done()]:
            await asyncio.wait(making)
        if self._machine and not self._is_saved:
            self._save_soon()
        if self._saving:
            await asyncio.wait({self._saving})

    async def _end(self) -> None:
        if tasks := [*self._tasks]:
            for task in tasks:
                task.cancel()
            await asyncio.wait(tasks, timeout=STOP_LIMIT_S)
        if self._machine:
            await self._stop(self._machine, LOST_LIMIT_S if self._lost.is_set() else STOP_LIMIT_S)
        await in_thread(shutil.rmtree, self._contents, ignore_errors=True)

    # The machine

    async def running(self) -> _Machine:
        while not self._machine:
            self._starting = self._starting or self._task(self._start(), self._context)
            await _result(self._starting)
        return self._machine

    async def _start(self) -> None:
        try:
            async with self._at_home:
                self._machine = await self._repeat(self._ready)
            if self._saved is None or not self._is_saved:
                self._save_soon()
        finally:
            self._starting = None

    async def _ready(self) -> _Machine:
        """A machine with the whole history, from the save if there is one, and with the commits that are on this
        computer. If it ends on the way, this starts again with another one, because nobody has worked on it yet."""
        spec = self._spec("default")
        try:
            machine, state = await self._new_machine(spec, self._saved)
        except SaveGone:
            self._saved = None
            machine, state = await self._new_machine(spec, None)
        try:
            if state["settings"] != await in_thread(_settings_of, spec):
                machine, state = await self._change_machine(machine, spec, state["first"])
            self._commits = {*state["commits"]}
            if state["first"] and state["first"]["id"] in self._commits:
                self._first = state["first"]
            await self._hand_over(machine)
        except BaseException:
            await to_the_end(self._stop(machine))
            raise
        return machine

    async def _new_machine(self, spec: SandboxSpec, saved: str | None) -> tuple[_Machine, dict[str, Any]]:
        """A machine that is ready, and what it says about the history that it has."""
        settings = await in_thread(_settings_of, spec)
        try:
            with self._on_start(saved):
                sandbox = await self._provider.create(replace(spec, setup=SETUP + spec.setup, saved=saved))
                self._on_machine(sandbox.id, True)
                machine = _Machine(sandbox)
                try:
                    return machine, await machine.prepare(settings)
                except BaseException:
                    await to_the_end(self._stop(machine))
                    raise
        except FileProblem as problem:  # It is about the settings, and no agent can change those.
            raise SettingsError(f"sandbox.default: `build` does not build: {problem.reason}") from problem

    async def _change_machine(
        self, old: _Machine, spec: SandboxSpec, first: dict[str, str] | None
    ) -> tuple[_Machine, dict[str, Any]]:
        """Bring the history to a machine with other settings (F9)."""
        new, state = await self._new_machine(spec, None)
        try:
            known = (await old.ask("everything"))["commits"]
            parents_first = TopologicalSorter({id: {about["parent"]} - {None} for id, about in known.items()})
            commits = [
                _New(id, known[id]["parent"], {name: _file(name, it) for name, it in known[id]["changed"].items()}, {})
                for id in parents_first.static_order()
            ]
            contents = {}
            for commit in commits:
                files = [file for file in commit.changed.values() if file and file.link is None]
                await self._bring(old, commit.id, files)
                contents.update({file.hash: self._content(file) for file in files})
            await self._reach(new, lambda: self._make(new, commits, contents, first))
        except BaseException:
            await to_the_end(self._stop(new))
            raise
        await self._stop(old)
        self._is_saved = False
        return new, {**state, "commits": [commit.id for commit in commits], "first": first}

    async def _hand_over(self, machine: _Machine) -> None:
        """Give the machine the commits that are on this computer and that it does not have."""
        commits: list[_New] = []
        contents: dict[str, Path] = {}
        before: dict[CommitId, Tree] = {}
        for id in await in_thread(self._home.commits):
            source = await in_thread(self._home.source, id)
            if id not in self._commits:
                new, given = await in_thread(_difference, id, next(iter(before), None), source[1], before, [source])
                commits.append(new)
                contents.update(given)
            before = {id: source[1]}
        if commits:
            await self._reach(machine, lambda: self._make(machine, commits, contents, self._first))
            for new in commits:
                self._learn(new)
            self._is_saved = False

    async def _stop(self, machine: _Machine, limit_s: float = STOP_LIMIT_S) -> None:
        with suppress(MinicombError, TimeoutError):  # Then the record goes on naming it.
            async with asyncio.timeout(limit_s):
                await self._repeat(machine.sandbox.stop)
                self._on_machine(machine.sandbox.id, False)

    def _save_soon(self) -> None:
        """Save the machine in the background, once it is quiet. If a save is under way, another one follows it (F2)."""
        self._is_saved = not self._provider.saves
        if not self._is_saved and not self._saving:
            self._saving = self._task(self._save(), self._context)

    async def _save(self) -> None:
        try:
            while not self._is_saved:
                machine = await self.running()
                latest = time.monotonic() + MOST_UNSAVED_S
                while not self._ending.is_set():
                    now = time.monotonic()
                    wait_s = min(max(machine.quiet_in(), self._next_save - now), latest - now)
                    if wait_s <= 0:
                        break
                    with suppress(TimeoutError):
                        await asyncio.wait_for(self._ending.wait(), wait_s)
                self._is_saved = True
                commits = (await self.ask("name_safe"))["commits"]
                try:
                    saved, seconds = await self._repeat(machine.save)
                except SandboxEnded:
                    raise
                except MinicombError:  # The save before is still there, and the next commit tries again.
                    self._is_saved = False
                    return
                self._next_save = time.monotonic() + SAVE_PAUSE * seconds
                older, self._saved = self._saved, saved
                self._on_saved(saved, commits, seconds)
                await in_thread(self._home.forget, commits)
                if older:
                    with suppress(MinicombError):  # It ends by itself after KEPT_S.
                        await self._provider.forget(older)
        except Exception as error:  # Nobody waits for this, and without saves, a loss would cost everything.
            await self.lose(error)
        finally:
            self._saving = None

    # Making commits

    async def _begin(self, files: Path | None, id: CommitId) -> CommitId:
        async with self._work() as work:
            source, digest = await in_thread(self._take_in, files, work / "new")
            if self._first and self._first["digest"] == digest:
                return self._first["id"]
            first = {"id": id, "digest": digest}
            await self._commit(id, None, source[1], {}, [source], first)
            self._first = first
        return id

    async def _reading(self, files: Reading | Path) -> Reading:
        """For a folder of this computer, a commit with its files. Its ID says what is in it, so there is only one."""
        if isinstance(files, Reading):
            return files

        async def make() -> Reading:
            async with self._work() as work:
                source, digest = await in_thread(self._take_in, files, work / "new")
                await self._commit(digest[:32], None, source[1], {}, [source])
            return Reading(digest[:32])

        return await self.once(await in_thread(_looks_of, files), make)

    def _take_in(self, files: Path | None, copy: Path) -> tuple[Source, str]:
        """A copy of a folder without keys, and its digest."""
        copy.mkdir()
        if files:
            copy_folder(files, copy)
        source = self._home.take_in(copy)
        return source, trees.digest_of(trees.covered(source[1], None))

    async def _commit(
        self,
        id: CommitId,
        parent: CommitId | None,
        tree: Tree,
        known: Mapping[CommitId, Tree],
        given: Sequence[Source],
        first: dict[str, str] | None = None,
    ) -> None:
        """Make a commit with the files of `tree`. Their contents are in the commits `known`, or here in `given`."""
        if id not in self._commits:
            machine = await self.running()
            new, contents = await in_thread(_difference, id, parent, tree, known, given)
            await self._reach(machine, lambda: self._make(machine, [new], contents, first))
            self._learn(new)
            self._remember(id, tree)
            self._save_soon()

    async def _make(
        self, machine: _Machine, commits: Sequence[_New], contents: Mapping[str, Path], first: dict[str, str] | None
    ) -> None:
        """Let a machine make commits, one after the other. `contents` says which file has the content with a hash."""
        sizes = {
            file.hash: file.size
            for new in commits
            for name, file in new.changed.items()
            if file and file.link is None and name not in new.sources
        }
        asked = [
            {
                "id": new.id,
                "parent": new.parent,
                "changed": {name: _entry(file) for name, file in new.changed.items()},
                "sources": new.sources,
            }
            for new in commits
        ]
        if sum(sizes.values()) <= PIECE:
            blobs = await in_thread(
                lambda: {hash: base64.b64encode(contents[hash].read_bytes()).decode() for hash in sizes}
            )
            await machine.ask("make", commits=asked, blobs=blobs, uploaded=None, first=first)
            return
        async with self._work() as work:
            await in_thread(_link_all, {work / hash: contents[hash] for hash in sizes})
            there = new_id()
            await machine.upload(work, there)
            await machine.ask("make", commits=asked, blobs={}, uploaded=there, first=first)

    def learn_from(self, turn: Mapping[str, Any], parent: CommitId) -> None:
        """A turn has made a commit. `turn` is what the machine said about it."""
        if turn["files"] is None:
            self._commits.add(turn["commit"])
        else:
            changed = {name: _file(name, entry) for name, entry in turn["files"].items()}
            self._learn(_New(turn["commit"], parent, changed, {}))
        self._save_soon()

    def _learn(self, new: _New) -> None:
        self._commits.add(new.id)
        if new.parent and len(new.changed) <= MOST_CHANGED:
            self._deltas[new.id] = new.parent, new.changed

    # Knowing what is in them

    @asynccontextmanager
    async def _home_unless_machine(self) -> AsyncIterator[PlainCommits | None]:
        """The commits at home, as long as nothing had to run. None when a machine has them."""
        if self._saved:
            await self.running()
        if not self._machine:
            async with self._at_home:
                if not self._machine:
                    yield self._home
                    return
        yield None

    async def _tree(self, id: CommitId) -> Tree:
        """All files of a commit."""
        async with self._home_unless_machine() as home:
            if home:
                return await in_thread(home.tree, id)
        at, steps = id, list[Delta]()
        while at not in self._trees and at in self._deltas and len(steps) < MOST_STEPS:
            at, changed = self._deltas[at]
            steps.insert(0, changed)
        tree = self._trees.get(at)
        if tree is None:
            tree = _tree_of((await self.ask("list_files", commit=at))["files"])
        if steps:
            tree = await in_thread(_after, tree, steps)
        self._remember(id, tree)
        return tree

    def _remember(self, id: CommitId, tree: Tree) -> None:
        self._trees.pop(id, None)
        self._trees[id] = tree
        while len(self._trees) > MOST_TREES:
            del self._trees[next(iter(self._trees))]

    # Bringing contents to this computer

    def _content(self, file: File) -> Path:
        return self._contents / file.hash

    def _beside(self, tree: Tree, file: File) -> list[File]:
        """A file, and small ones that stand close to it, because whoever reads one often reads more of them."""
        names = sorted(tree)
        at = bisect.bisect_left(names, file.name)
        found, size = [file], file.size
        for name in names[max(at - MOST_BESIDE // 2, 0) : at + MOST_BESIDE // 2]:
            other = tree[name]
            if other != file and size + other.size <= PIECE:
                found.append(other)
                size += other.size
        return found

    async def _bring(self, machine: _Machine, at: CommitId, files: Iterable[File]) -> None:
        """Bring the contents of files of a commit here, if they are not here yet."""
        wanted = {file.hash: file for file in files if file.link is None}
        here = await in_thread(lambda: {hash for hash, file in wanted.items() if self._content(file).exists()})
        missing = {hash: file for hash, file in wanted.items() if hash not in here}
        places = {hash: (at, file.name) for hash, file in missing.items()}

        async def in_the_answer() -> None:
            contents = (await machine.ask("contents", files=places))["contents"]
            await in_thread(self._keep, contents)

        async def as_files() -> None:
            there = new_id()
            await machine.ask("lay_out", files=places, folder=there)
            async with self._work() as work:
                await machine.download(there, work)
                await machine.ask("discard", folder=there)
                await in_thread(self._move_in, work, places)

        if missing:
            is_small = sum(file.size for file in missing.values()) <= PIECE
            await self._reach(machine, in_the_answer if is_small else as_files)

    def _keep(self, contents: Mapping[str, str]) -> None:
        for hash, content in contents.items():
            new = self._contents / new_id()
            new.write_bytes(base64.b64decode(content))
            new.replace(self._contents / hash)

    def _move_in(self, folder: Path, hashes: Iterable[str]) -> None:
        for hash in hashes:
            path = folder / hash
            if not path.is_file() or content_of(path).hash != hash:
                raise TransientError("a part of the files got lost on their way from the machine")
            shutil.move(path, self._contents / hash)

    def _lay_out(self, files: Iterable[File], target: Path) -> None:
        for file in files:
            path = target / file.name
            path.parent.mkdir(parents=True, exist_ok=True)
            if file.link is not None:
                path.symlink_to(file.link)
            else:
                shutil.copyfile(self._content(file), path)
                path.chmod(0o755 if file.executable else 0o644)

    @asynccontextmanager
    async def _work(self) -> AsyncIterator[Path]:
        """An empty folder for unfinished work."""
        folder = await in_thread(self._home.folder)
        try:
            yield folder
        finally:
            await in_thread(shutil.rmtree, folder, ignore_errors=True)


class _View:
    """A view on the machine, where `id` is its name."""

    def __init__(self, history: Layers, at: CommitId, env: Mapping[str, str]) -> None:
        self.id = new_id()
        self.history = history
        self._at = at
        self._env = env
        self._box = 1
        """The number of the box in which commands run now. Each turn has a new one."""
        self._is_closed = False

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
        given = {"cwd": cwd or WORKSPACE, "env": {**self._env, **(env or {})}, "timeout_s": timeout_s}
        return await self.history.do(self._exec(f"{command}\0{stdin or ''}", given, on_output), is_stopped=True)

    async def _exec(self, stdin: str, given: Mapping[str, Any], on_output: Callable[[str], None] | None) -> ExecResult:
        machine = await self.history.running()
        box = self._box
        try:
            result, is_over = await machine.run(stdin, on_output, view=self.id, box=box, **given)
        except SandboxEnded as error:
            await self.history.lose(error)
        except TransientError:
            await self._stop(box)  # This also finds out whether the machine is lost.
            raise
        except asyncio.CancelledError:
            if not self.history.is_over:
                with suppress(MinicombError, TimeoutError):  # Otherwise it ends with its turn.
                    async with asyncio.timeout(KILL_LIMIT_S):
                        await self._stop(box)
            raise
        if is_over:
            self._leave(box)
        return result

    async def _stop(self, box: int) -> None:
        """End a box. A command that is still on its way there does nothing."""
        self._leave(box)
        await self.history.ask("stop", view=self.id, box=box)

    def _leave(self, box: int) -> None:
        self._box = max(self._box, box + 1)

    async def commit(self, id: CommitId) -> Committed:
        async def commit() -> Committed:
            box = self._box
            self._leave(box)
            said = await self.history.ask("commit", view=self.id, id=id, box=box, keys=self.history.secrets.forms)
            if said["commit"] != self._at:
                self.history.learn_from(said, self._at)
            self._at = said["commit"]
            changed, added, deleted, put_back, left_out = (
                replace(trees.names_of(said[kind]["first"]), count=said[kind]["count"])
                for kind in ("changed", "added", "deleted", "put_back", "left_out")
            )
            return Committed(self._at, changed, added, deleted, put_back, left_out)

        return await self.history.once(id, commit)

    async def move(self, to: CommitId) -> None:
        box = self._box
        self._leave(box)
        await self.history.do(self.history.ask("move", view=self.id, to=to, box=box))
        self._at = to

    async def close(self) -> None:
        if not self._is_closed and not self.history.is_over:
            self._is_closed = True
            await self.history.do(self.history.ask("close", view=self.id))


class _Machine:
    """Talks to `on_machine.py` in a sandbox."""

    def __init__(self, sandbox: Sandbox) -> None:
        self.sandbox = sandbox
        self._asking = 0
        self._last = time.monotonic()
        """When something last began or ended here."""
        self._copies = 0
        self._no_copy, self._no_save = asyncio.Event(), asyncio.Event()
        self._no_copy.set()
        self._no_save.set()

    def quiet_in(self) -> float:
        """In how many seconds it can be quiet at the earliest. Commands that are running in views do not count."""
        return QUIET_S if self._asking else self._last + QUIET_S - time.monotonic()

    @contextmanager
    def _in_use(self) -> Iterator[None]:
        self._asking += 1
        try:
            yield
        finally:
            self._asking -= 1
            self._last = time.monotonic()

    @asynccontextmanager
    async def _copying(self) -> AsyncIterator[None]:
        while not self._no_save.is_set():
            await self._no_save.wait()
        self._copies += 1
        self._no_copy.clear()
        try:
            with self._in_use():
                yield
        finally:
            self._copies -= 1
            if not self._copies:
                self._no_copy.set()

    async def upload(self, source: Path, name: str) -> None:
        """Bring a folder there, as `name` in `stage/`."""
        async with self._copying():
            await self.sandbox.upload(source, f"{PLACE}/stage/{name}")

    async def download(self, name: str, target: Path) -> None:
        async with self._copying():
            await self.sandbox.download(f"{PLACE}/stage/{name}", target)

    async def save(self) -> tuple[str, float]:
        """Save the history, and say how many seconds that took. No folder is on its way meanwhile, because at Sail a
        save cuts it off."""
        self._no_save.clear()
        try:
            await self._no_copy.wait()
            started = time.monotonic()
            return await self.sandbox.save(PLACE, KEPT_S), time.monotonic() - started
        finally:
            self._no_save.set()

    async def prepare(self, settings: str) -> dict[str, Any]:
        """Bring the helper there, and let it make the machine ready. Return its `commits`, its `first` one and the
        `settings` with which it was made."""
        if (await self.sandbox.exec(CHECK_PYTHON, timeout_s=ASK_LIMIT_S)).exit_code:
            raise _unfit("has no Python 3.9 or newer")
        with tempfile.TemporaryDirectory() as folder:
            for module in (*map(Path(__file__).with_name, ("on_machine.py", "layerfs.py")), patterns_module.__file__):
                shutil.copy(module, folder)
            await self.sandbox.upload(Path(folder), f"{PLACE}/helper")
        return await self.ask("prepare", settings=settings)

    async def ask(self, do: str, **arguments: Any) -> dict[str, Any]:
        """Asking again is always fine."""
        with self._in_use():
            result = await self.sandbox.exec(HELPER, stdin=_request(do, arguments), timeout_s=ASK_LIMIT_S)
        if result.exit_code:  # Something killed the helper.
            said = result.stderr.strip()[-1000:]
            raise TransientError(f"the machine did not finish `{do}`, exit code {result.exit_code}: {said}")
        answer = json.loads(result.stdout)
        match answer.get("problem"):
            case None:
                return answer
            case "file":
                raise FileProblem(answer["text"])
            case "image":
                raise _unfit(answer["text"])
            case "machine":
                raise SettingsError(
                    f"sandbox.default: a view does not start on its machine: {answer['text']}\nIt has to be a virtual "
                    "machine with a new Linux, as those of Modal and Sail are"
                )
            case "lost":
                raise TransientError(answer["text"])
            case "full" | "dead":  # A new machine from the last save has room again, and a store that works.
                raise SandboxEnded(answer["text"])
        raise MinicombError(f"`{do}` failed on the machine: {answer['text']}")

    async def run(
        self, stdin: str, on_output: Callable[[str], None] | None, **arguments: Any
    ) -> tuple[ExecResult, bool]:
        """Run a command in a view. `stdin` starts with the command and a NUL. Return its result, and whether its box
        ended with it."""
        mark = new_id()
        self._last = time.monotonic()
        try:
            result = await self.sandbox.exec(
                HELPER, stdin=_request("run", {**arguments, "mark": mark}) + stdin, on_output=on_output
            )
        finally:
            self._last = time.monotonic()
        said = re.search(f"{mark}(.*?){mark}", result.stderr, re.DOTALL)
        # Without the mark, something killed the helper.
        end: dict[str, Any] = json.loads(said[1]) if said else {"problem": result.stderr}
        if not said or "problem" in end:
            raise TransientError(f"a command did not run to its end: {end['problem']}")
        stderr = result.stderr[: said.start()] + result.stderr[said.end() :]
        return ExecResult(end["exit_code"], result.stdout, stderr), end["is_over"]


def _unfit(problem: str) -> SettingsError:
    return SettingsError(
        f"sandbox.default: its image {problem}; use one that is based on Debian or Ubuntu, or install python3, "
        "iproute2, iptables and curl in it"
    )


def _request(do: str, arguments: Mapping[str, Any]) -> str:
    """In ASCII, so names that are no text arrive as they are."""
    text = json.dumps({"do": do, **arguments})
    return f"{len(text)}\n{text}"


def _entry(file: File | None) -> list[Any] | None:
    """A file as `on_machine.py` writes it."""
    return [file.hash, file.size, file.executable, file.link] if file else None


def _file(name: str, entry: Sequence[Any] | None) -> File | None:
    return File(name, size=entry[1], hash=entry[0], executable=entry[2], link=entry[3]) if entry else None


def _tree_of(files: Mapping[str, Sequence[Any]]) -> Tree:
    """The files of a commit, as the machine lists them."""
    return {name: file for name, entry in files.items() if (file := _file(name, entry))}


def _after(tree: Tree, steps: Iterable[Delta]) -> Tree:
    """The files of `tree` after these changes."""
    files: dict[str, File | None] = dict(tree)
    for changed in steps:
        files.update(changed)
    return {name: file for name, file in files.items() if file}


def _difference(
    id: CommitId, parent: CommitId | None, tree: Tree, known: Mapping[CommitId, Tree], given: Sequence[Source]
) -> tuple[_New, dict[str, Path]]:
    """What a machine has to know to make a commit with these files, and where the contents are that it has to get.

    The other contents are in the commits `known`. A file of the same name is best, because then nothing is copied."""
    before = known[parent] if parent else {}
    changed: dict[str, File | None] = {name: file for name, file in tree.items() if before.get(name) != file}
    changed |= {name: None for name in before if name not in tree}
    contents = {file.hash: top / name for top, files in given for name, file in files.items() if file.link is None}
    sources: dict[str, tuple[CommitId, str]] = {}
    anywhere: dict[str, tuple[CommitId, str]] = {}
    for name, file in changed.items():
        if not file or file.link is not None:
            continue
        for commit, files in known.items():
            other = files.get(name)
            if other and other.link is None and other.hash == file.hash:
                sources[name] = commit, name
        if name not in sources and file.hash not in contents:
            anywhere = anywhere or {
                other.hash: (commit, there)
                for commit, files in known.items()
                for there, other in files.items()
                if other.link is None
            }
            sources[name] = anywhere[file.hash]
    return _New(id, parent, changed, sources), contents


def _settings_of(spec: SandboxSpec) -> str:
    """What a machine cannot change once it is there. Its lifetime begins anew with each."""
    build = spec.build and [(name, *content_of(spec.build / name)) for name in files_and_links(spec.build)]
    hosts = None if spec.network else sorted(spec.reachable)
    return json.dumps([spec.image, build, spec.setup, spec.cpus, spec.memory_mb, spec.network, hosts])


def _looks_of(folder: Path) -> str:
    """Changes when somebody changes a file of the folder, without reading them all."""
    looks = [str(folder)]
    for name in files_and_links(folder):
        status = (folder / name).lstat()
        looks.append(f"{name}\0{status.st_mode} {status.st_ino} {status.st_size} {status.st_ctime_ns}")
    return hashlib.sha256("\0".join(looks).encode(errors="surrogateescape")).hexdigest()


def _link_all(places: Mapping[Path, Path]) -> None:
    for new, old in places.items():
        try:
            os.link(old, new)
        except OSError:  # They may be on two disks.
            shutil.copy2(old, new)


async def _result[T](task: asyncio.Task[T]) -> T:
    """What a task gives. If this is cancelled, the task goes on."""
    await asyncio.wait({task})
    return task.result()


async def _ended(task: asyncio.Task[Any]) -> None:
    await asyncio.wait({task})
