"""The history of one item: its commits, which are always on this computer, and its views, which are elsewhere.

What a commit has is a small table, so whatever only concerns names happens here, without a journey: which files there
are, what a change makes, and what lands. The contents are here, or where the views are."""

from __future__ import annotations

import asyncio
import hashlib
import os
import posixpath
import shutil
import stat
from collections.abc import Awaitable, Callable, Collection, Coroutine, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any, NoReturn, Protocol

from minicomb.engine import trees
from minicomb.engine.delivery import delivery
from minicomb.engine.history import Bring, Change, Copy, Reading, Remove, View, Views, ViewSpec, Write
from minicomb.engine.secrets import Secrets
from minicomb.engine.store import Store, copy_file
from minicomb.engine.trees import CommitId, Committed, File, Tree, new_id
from minicomb.errors import FileProblem, MinicombError, SandboxEnded, SaveGone, TransientError
from minicomb.folders import copy_folder, files_and_links, new_folder
from minicomb.patterns import Patterns, covers
from minicomb.protocols import SandboxProvider, SandboxSpec
from minicomb.waiting import Repeat, in_thread, to_the_end

_SMALL = 64_000
"""How large a file may be that is brought along when another one of its folder is read, in bytes."""

_MOST_NEIGHBOURS = 200


class Kind(Protocol):
    def __call__(
        self,
        home: Home,
        *,
        provider: SandboxProvider,
        spec: Callable[[str], SandboxSpec],
        saved: str | None,
        on_machine: Callable[[str, bool], None],
        on_saved: Callable[[str, float], None],
    ) -> Views: ...


class _Ended(Exception):
    """A sandbox has ended, so nothing is to be repeated in it."""


class Home:
    """What both kinds of views share: the store of the item on this computer, and what happens when a sandbox is
    lost."""

    def __init__(
        self,
        folder: Path,
        secrets: Secrets,
        repeat: Repeat,
        on_lost: Callable[[str], None],
        on_unsaved: Callable[[str], None],
        reads_only: bool,
    ) -> None:
        self.store = Store(folder)
        self.brought = Store(new_folder())
        """Contents that came from the views. The record does not need them."""
        self.brought.prepare()
        self.reads_only = reads_only
        """Whether somebody else may be using the folder, so nothing in it is changed."""
        if not reads_only:
            self.store.prepare()
        self.secrets = secrets
        self.repeat = repeat
        self._on_lost = on_lost
        self.on_unsaved = on_unsaved
        """Told why a save failed."""
        self._tasks: set[asyncio.Task[Any]] = set()
        self.lost, self.closed = asyncio.Event(), asyncio.Event()

    @property
    def is_over(self) -> bool:
        return self.lost.is_set() or self.closed.is_set()

    # Contents

    def missing(self, files: Iterable[File]) -> list[File]:
        """Those whose contents are not on this computer."""
        return [file for file in files if self.store.lacks(file) and self.brought.lacks(file)]

    def place(self, file: File) -> Path:
        """Where the content of a file is that is not `missing`."""
        return (self.brought if self.store.lacks(file) else self.store).place(file.hash)

    def lay_out(
        self, files: Tree, to: Path, *, is_read_only: bool, place: Callable[[File], Path] | None = None
    ) -> None:
        """Put these files into the folder `to`, which is new or empty. `is_read_only` says that nobody writes to them
        there, so they need not be copies. Their contents are at `place`, or here. Raise `FileProblem` when this
        computer takes two of their names for one, as a Mac does with `a` and `A`."""
        to.mkdir(exist_ok=True)
        try:
            for folder in sorted(trees.folders_of(files)):
                os.mkdir(f"{to}/{folder}")
            for name in sorted(files):  # One folder after the other is three times as fast.
                file, new = files[name], f"{to}/{name}"
                if file.link is not None:
                    os.symlink(file.link, new)
                    continue
                kept, mode = (place or self.place)(file), 0o755 if file.executable else 0o644
                status = kept.stat()
                if is_read_only and (stat.S_IMODE(status.st_mode), status.st_mtime_ns) == (mode, file.time):
                    try:
                        os.link(kept, new)
                        continue
                    except OSError:  # Some disks have no hard links, and the others have a limit for each file.
                        pass
                copy_file(kept, new)
                os.chmod(new, mode)
                os.utime(new, ns=(file.time, file.time))
        except FileExistsError as error:
            raise FileProblem(f"this computer takes {error.filename} for the name of another file too") from None

    # What may be lost

    async def do[T](self, work: Coroutine[Any, Any, T]) -> T:
        """What `work` gives. If a sandbox is lost before that, this waits until the history is closed (F4)."""
        task = asyncio.create_task(self._unless_lost(work))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            task.cancel()
            await to_the_end(_ended(task))
            raise
        finally:
            work.close()  # If it has not begun, Python would warn.
        return task.result()

    async def _unless_lost[T](self, work: Coroutine[Any, Any, T]) -> T:
        if self.closed.is_set():  # The next history with the same folder may be there already.
            raise asyncio.CancelledError
        try:
            result = await work
        except Exception:
            if not self.is_over:
                raise
        else:
            if not self.is_over:
                return result
        await self.lose()

    async def reach[T](self, operation: Callable[[], Awaitable[T]]) -> T:
        """Do something in a sandbox that may be repeated. If that does not help, the sandbox is lost."""

        async def once() -> T:
            try:
                return await operation()
            except SandboxEnded as error:
                raise _Ended(str(error)) from error

        try:
            return await self.repeat(once)
        except (_Ended, TransientError) as error:
            await self.lose(error)

    async def lose(self, why: Exception | None = None) -> NoReturn:
        """A sandbox is lost. Say `why`, if nobody has yet, and wait until the history is closed."""
        if not self.is_over:
            self.lost.set()
            self._on_lost(str(why))
        await self.closed.wait()
        raise asyncio.CancelledError

    async def close(self) -> None:
        self.closed.set()
        for task in (tasks := [*self._tasks]):
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=60)
        await in_thread(shutil.rmtree, self.brought.folder, ignore_errors=True)


@contextmanager
def aside() -> Iterator[Path]:
    """An empty folder outside of the record, for files that may still have keys in them. It is deleted at the end."""
    folder = new_folder()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


async def _ended(task: asyncio.Task[Any]) -> None:
    await asyncio.wait({task})


class History:
    """The history of one item.

    A name that leads out of the folder, directly or through a link, raises `FileProblem`, and so does one with a file
    where a folder has to be. An absolute link always leads out. Links on the way are followed. At the end of a name,
    `read` and `Write` follow one too, and `Copy` and `Bring` take the link itself. A pattern follows none.

    Whatever breaks off on the way is repeated in here, so a `TransientError` comes only from `View.exec`, and then the
    message may be sent again. On a machine that is lost, every call waits until its task is cancelled or the history is
    closed, and then raises `CancelledError`, and `close` waits for no save.
    """

    def __init__(
        self,
        kind: Kind,
        *,
        folder: Path,
        secrets: Secrets,
        repeat: Repeat,
        on_lost: Callable[[str], None],
        on_unsaved: Callable[[str], None] = lambda why: None,
        reads_only: bool = False,
        **others: Any,
    ) -> None:
        self._home = Home(folder, secrets, repeat, on_lost, on_unsaved, reads_only)
        self._store = self._home.store
        self._first = folder / "first"
        self._run = new_id()
        self._bringing = asyncio.Lock()
        self._views = kind(self._home, **others)

    async def begin(self, files: Path | None, id: CommitId, place: str = ".", *, may_differ: bool = True) -> CommitId:
        """The first commit, with the file or the folder `files` at `place`, or empty. An item that goes on gets the one
        it had if it began with the same files there, and `id` is not used. If they are others, it gets a new one, or
        unless they `may_differ`, this raises `MinicombError` and changes nothing."""
        return await self._home.do(in_thread(self._begin, files, id, place, may_differ))

    async def has(self, commits: Sequence[CommitId]) -> Sequence[bool]:
        """Which of these commits are there, for an item that goes on."""
        return await self._home.do(self._have(commits))

    async def files(self, at: CommitId, patterns: Patterns = None) -> Sequence[File]:
        """The files and links that `patterns` cover, sorted by name."""
        return await self._home.do(in_thread(lambda: trees.covered(self._store.tree(at), patterns)))

    async def tree(self, at: CommitId) -> Tree:
        """All files and links, by name."""
        return await self._home.do(in_thread(self._store.tree, at))

    async def read(self, at: CommitId, name: str) -> bytes:
        """The content of a file. A link counts as the file that it leads to. Raise `FileProblem` when there is none."""
        tree = await self.tree(at)
        return await self.content(tree, trees.file_at(tree, name))

    async def content(self, tree: Tree, file: File) -> bytes:
        """The content of one of these files. With a small one come others of its folder, so a loop over many of them
        does not make a journey for each."""

        def near() -> list[File]:
            folder = posixpath.dirname(file.name)
            small = [one for name, one in tree.items() if posixpath.dirname(name) == folder and one.size <= _SMALL]
            return sorted(small, key=lambda one: (one.name < file.name, one.name))[:_MOST_NEIGHBOURS]

        async def content() -> bytes:
            if self._home.missing([file]):
                async with self._bringing:
                    await self._bring([file, *(near() if file.size <= _SMALL else ())])
            return await in_thread(self._home.place(file).read_bytes)

        return await self._home.do(content())

    async def fetch(self, at: CommitId, patterns: Patterns, to: Path, folder: str = ".") -> None:
        """Put the files of `folder` that `patterns` cover into the empty local folder `to`. What this computer has
        already does not travel again. A link that leads out of `folder` is left out, because Python would follow it on
        this computer."""
        await self._fetch(lambda: {f.name: f for f in trees.fetched(self._store.tree(at), patterns, folder)}, to)

    async def deliver(self, at: CommitId, patterns: Patterns, to: Path) -> None:
        """Put what `patterns` deliver into the empty local folder `to`, as `delivery` says. No link leads out of it.
        Raise `FileProblem` when a new name or link has a key in it."""

        def chosen() -> Tree:
            files = delivery(self._store.tree(at), patterns)
            self._check([*files, *(file.link for file in files.values() if file.link)])
            return files

        await self._fetch(chosen, to)

    async def _fetch(self, choose: Callable[[], Tree], to: Path) -> None:
        async def fetch() -> None:
            files = await in_thread(choose)
            await self._bring(files.values())
            await in_thread(partial(self._home.lay_out, files, to, is_read_only=False))

        await self._home.do(fetch())

    async def edit(self, tree: Tree, change: Change) -> dict[str, File]:
        """What these files are after a change. No commit has it yet, but the new contents are here."""
        return await self._home.do(in_thread(self._edit, tree, change))

    def make(self, at: CommitId, before: Tree, after: Tree, id: CommitId) -> Committed:
        """Make the commit `id`, which follows `at` and has the files `after`, and `at` has the files `before`. It only
        writes down what differs, so it needs no thread."""
        self._store.make(id, at, changed := trees.difference(before, after))
        return trees.committed(id, trees.kinds_of({*changed}, before, after), parent=at)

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
        """Make the commit `id`: what changed from `base` to `end` and is covered by `only`, on top of `onto`. The
        patterns and the names in the answer are relative to `folder`, and nothing outside it lands. `changed` names
        what landed. What `only` does not cover is in `put_back` if `onto` has it in another version, and otherwise in
        `left_out`.

        If `onto` is `base` and all of it lands, the commit is `end` itself, and if nothing lands, it is `onto`. Raise
        `WorkspaceBusy`, naming the files, when one that has to land is different in `onto` than in both `base` and
        `end`, or would be where another one needs a folder."""
        return await self._home.do(in_thread(self._land, onto, base, end, id, only, folder))

    async def shows_same(self, one: CommitId, other: CommitId, spec: ViewSpec) -> bool:
        """Whether a view shows the same of two commits, except for what the checks wrote. That may differ each time
        that they run, such as in how long they took."""

        def is_same() -> bool:
            shown = [
                trees.shown_by(trees.inside(self._store.tree(at), spec.folder), spec.sees, spec.writes, spec.evidence)
                for at in (one, other)
            ]
            written = [some for some in spec.evidence if some is not None]
            return all(any(covers(some, name) for some in written) for name in trees.difference(*shown))

        return await self._home.do(in_thread(is_same))

    async def open(self, at: CommitId, spec: ViewSpec) -> View:
        """A new view of a commit, or the one with the same name that came with a save."""

        async def open() -> View:
            tree = await in_thread(self._store.tree, at)
            trees.check_folder(tree, spec.folder)
            self._check([spec.folder])
            reading = {name: await self._reading(files) for name, files in spec.reading.items()}
            return await self._views.open(at, replace(spec, reading=reading))

        return await self._home.do(open())

    async def close(self) -> None:
        """Finish a last save within a time limit, and stop what is running. The history can be opened again until its
        save expires."""
        saved = await self._views.close()
        await self._home.close()
        if not self._home.reads_only:
            await in_thread(self._store.forget, saved)
        self._store.close()

    @property
    def views(self) -> Views:
        """For the tests."""
        return self._views

    # How it is done

    async def _have(self, commits: Collection[CommitId]) -> list[bool]:
        there = await in_thread(self._whole, commits, ())
        if not all(there):  # Only now, because it may start a machine.
            try:
                held = {*await self._views.holds()}  # A copy, because replies add to it meanwhile.
                there = await in_thread(self._whole, commits, held)
            except SaveGone:
                if self._home.reads_only:
                    raise
        return there

    def _whole(self, commits: Collection[CommitId], held: Collection[CommitId]) -> list[bool]:
        """Which of these commits have all their contents, here or with one of those that are `held`."""
        elsewhere = {hash for id in held if self._store.has(id) for hash in self._store.contents(id)}
        known: dict[CommitId | None, bool] = {None: True}
        for commit in commits:
            line: list[tuple[CommitId, CommitId | None, bool]] = []
            at: CommitId | None = commit
            while at not in known:
                assert at
                if self._store.has(at):
                    before, changed = self._store.read(at)
                    gone = [f for f in changed.values() if f and f.hash not in elsewhere and self._store.lacks(f)]
                    line.append((at, before, not gone))
                    at = before
                else:
                    known[at] = False
            for at, before, is_whole in reversed(line):
                known[at] = is_whole and known[before]
        return [known[commit] for commit in commits]

    async def _bring(self, files: Iterable[File]) -> None:
        if missing := await in_thread(self._home.missing, files):
            await self._views.bring(missing)

    def _begin(self, files: Path | None, id: CommitId, place: str, may_differ: bool) -> CommitId:
        new: dict[str, File] = {}
        if files:
            taken = self._take_in(files.resolve())  # So its contents are here in any case.
            trees.put(new, place, taken if files.is_dir() else taken["file"])
            self._check(new)  # The place has a name too.
        if self._first.exists():
            if self._store.tree(before := self._first.read_text()) == new:
                return before
            if not may_differ:
                raise MinicombError(
                    f"{files} or `input=` in the pipeline has changed since the item started; undo that, or start a "
                    "new run"
                )
        self._store.make(id, None, new)
        with self._store.work() as work:
            (work / "first").write_text(id)
            (work / "first").replace(self._first)
        return id

    def _take_in(self, source: Path) -> dict[str, File]:
        """What is in a folder now, or this file as `file`."""
        with aside() as copy:  # Somebody may change it at any time.
            if source.is_dir() and not source.is_symlink():
                copy_folder(source, copy)
            else:
                shutil.copy2(source, copy / "file", follow_symlinks=False)
            files = self._store.take_in(copy, self._home.secrets)
        self._check(files)
        return files

    def _check(self, names: Iterable[str]) -> None:
        """Raise `FileProblem` when no commit may have such a name (W9)."""
        for name in filter(self._home.secrets.are_in_name, names):
            raise FileProblem(f"{self._home.secrets.clean(name)} cannot be kept, because its name holds a key")

    def _edit(self, before: Tree, change: Change) -> dict[str, File]:
        tree = dict(before)
        match change:
            case Write(name, content):
                with aside() as folder:
                    (folder / "file").write_bytes(content)
                    trees.write(tree, name, self._store.take_in(folder, self._home.secrets)["file"])
            case Copy(name, to, of):
                trees.put(tree, to, trees.pick(self._store.tree(of) if of else tree, name))
            case Bring(path, to) if path.is_dir() and not path.is_symlink():
                trees.put(tree, to, self._take_in(path))
            case Bring(path, to) if path.is_symlink() or path.is_file():
                trees.put(tree, to, self._take_in(path)["file"])
            case Bring(path, _):
                raise FileProblem(f"{path} is {'not a file or a folder' if path.exists() else 'missing'}")
            case Remove(patterns):
                trees.remove(tree, patterns)
        self._check(tree.keys() - before.keys())
        return tree

    def _land(
        self, onto: CommitId, base: CommitId, end: CommitId, id: CommitId, only: Patterns, folder: str
    ) -> Committed:
        outer, inner = self._store.tree(onto), self._store.tree(end)
        landing = trees.land(outer, self._store.tree(base), inner, only, folder)
        if not landing.kinds["changed"]:
            return trees.committed(onto, landing.kinds)
        if onto == base and landing.tree == inner:
            return trees.committed(end, landing.kinds)
        self._store.make(id, onto, trees.difference(outer, landing.tree))
        return trees.committed(id, landing.kinds)

    async def _reading(self, files: Reading | Path) -> Reading:
        """For a folder of this computer, a commit with its files. As long as nobody changes them, it is one."""
        if isinstance(files, Reading):
            return files

        files = files.resolve()
        id = await in_thread(_looks_of, files, self._run)
        if not self._store.has(id):  # Then its contents are here too, because only `close` forgets some.
            await in_thread(lambda: self._store.make(id, None, self._take_in(files)))
        return Reading(id)


def _looks_of(folder: Path, run: str) -> str:
    """Changes when somebody changes a file of the folder, without reading them all. It is another one in each `run`,
    which may have other keys."""
    looks = [run, str(folder)]
    for name in files_and_links(folder):
        status = (folder / name).lstat()
        looks.append(f"{name}\0{status.st_mode} {status.st_ino} {status.st_size} {status.st_ctime_ns}")
    return hashlib.sha256("\0".join(looks).encode(errors="surrogateescape")).hexdigest()[:32]
