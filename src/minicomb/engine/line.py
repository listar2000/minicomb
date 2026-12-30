"""The line that a workspace stands on: where it is, what changes it, and what lands on it.

A line is a row of commits of one item, and its end is what the workspace shows. A step, a loop, a check and a command
each work on a line of their own, a branch, and what they did lands on the line that they came from. The rules that the
numbers name are in docs/dev/history.md.

What a pipeline's code changes is collected (C10): the line knows at once which files it then has, or that it cannot be
done, and the commit is made when somebody needs it. So writing a hundred small files takes one journey to where the
history is, and code that only reads what it wrote takes none.
"""

from __future__ import annotations

import asyncio
import hashlib
import posixpath
import shutil
from collections import OrderedDict, defaultdict
from collections.abc import Awaitable, Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from minicomb.engine import trees
from minicomb.engine.history import (
    Bring,
    Change,
    CommitId,
    Committed,
    Copy,
    File,
    History,
    Reading,
    Remove,
    View,
    ViewSpec,
    Write,
    new_id,
)
from minicomb.engine.secrets import Secrets
from minicomb.engine.trees import Tree
from minicomb.engine.waiting import Repeat, in_thread
from minicomb.errors import FileProblem, MinicombError, WorkspaceBusy
from minicomb.folders import content_of, files_and_links, new_folder
from minicomb.patterns import Patterns, below, covers, names_in, overlap
from minicomb.protocols import ExecResult
from minicomb.workspace import Files, KeptFolder, Ran, Version, Workspace

_MOST_COLLECTED = 4_000_000
"""How many bytes a line collects before it makes a commit of them."""

_MOST_KEPT = 8_000_000
"""How many bytes of files that were read or written an item keeps, so that they need not be brought again."""

_MOST_LISTED = 50_000
"""Of how many files an item keeps what is known about them, in all its commits together."""

_SMALL = 64_000
"""How large a file may be that is brought along when another one of its folder is read, in bytes."""

_MOST_NEIGHBOURS = 200


@dataclass(frozen=True)
class Command:
    """What `ws.run` was asked to do. The patterns are relative to the workspace."""

    command: str
    sees: Patterns = None
    writes: Patterns = ()
    timeout_s: float | None = None
    env: Mapping[str, str] = field(default_factory=dict)


type Run = Callable[[Workspace, Command], Awaitable[Ran]]


class _Commit:
    """A commit that is there, or one that will be made when somebody needs it."""

    def __init__(self, id: CommitId, needs: Sequence[_Commit] = (), *, is_open: bool = False) -> None:
        self.id = id
        self.needs = [*needs]
        """Which commits it is made from, the one that it changes first. Empty once it is there."""
        self.changes: list[Change] = []
        self.tree: Tree | None = None
        """Its files, if they are known and it is not made yet."""
        self.size = 0
        """How many bytes its changes hold."""
        self.is_open = is_open
        """Whether more changes may be collected in it, because nobody has seen it yet."""
        self.lock = asyncio.Lock()


class _Kept[T]:
    """The things used last, by a name, as many as fit."""

    def __init__(self, most: int) -> None:
        self._most = most
        self._size = 0
        self._things: OrderedDict[str, tuple[T, int]] = OrderedDict()

    def get(self, name: str) -> T | None:
        if name not in self._things:
            return None
        self._things.move_to_end(name)
        return self._things[name][0]

    def keep(self, name: str, thing: T, size: int) -> None:
        if name not in self._things:
            self._things[name] = thing, size
            self._size += size
        while self._size > self._most and len(self._things) > 1:
            self._size -= self._things.popitem(last=False)[1][1]


class _Item:
    """What all lines of an item share: its history, and what is known of it on this computer."""

    def __init__(self, history: History, secrets: Secrets, repeat: Repeat, run: Run) -> None:
        self.history = history
        self.secrets = secrets
        self.repeat = repeat
        self.run = run
        self._trees = _Kept[Tree](_MOST_LISTED)
        self._contents = _Kept[bytes](_MOST_KEPT)
        """By their hash."""
        self._folders: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        """The folders of which a small file was read."""

    async def make(self, commit: _Commit) -> CommitId:
        """See to it that a commit is there."""
        commit.is_open = False
        waiting = [commit]
        while waiting:
            last = waiting[-1]
            if planned := next((need for need in last.needs if need.needs), None):
                waiting.append(planned)
                continue
            async with last.lock:
                if last.needs:
                    await self.history.change(last.needs[0].id, tuple(last.changes), last.id)
                    if last.tree is not None:
                        self._trees.keep(last.id, last.tree, len(last.tree))
                    last.needs, last.changes, last.tree = [], [], None
            waiting.pop()
        return commit.id

    async def tree(self, commit: _Commit) -> Tree:
        if (known := self._known(commit)) is not None:
            return known
        await self.make(commit)
        async with commit.lock:
            if (known := self._known(commit)) is not None:
                return known
            tree = {file.name: file for file in await self.history.files(commit.id)}
            self._trees.keep(commit.id, tree, len(tree))
        return tree

    def _known(self, commit: _Commit) -> Tree | None:
        return self._trees.get(commit.id) if commit.tree is None else commit.tree

    async def content(self, commit: _Commit, file: File) -> bytes:
        """The content of a file that this commit has. The first small file of a folder is read alone, and with the next
        one come others from there, so a loop over many of them does not make a journey for each."""
        if (known := self._contents.get(file.hash)) is not None:
            return known
        # An older one that has the same may be there already.
        while commit.needs and (tree := self._known(commit.needs[0])) and tree.get(file.name) == file:
            commit = commit.needs[0]
        await self.make(commit)
        folder = posixpath.dirname(file.name)
        if file.size > _SMALL:
            return await self.history.read(commit.id, file.name)
        is_first = folder not in self._folders
        async with self._folders[folder]:
            if not is_first and self._contents.get(file.hash) is None:
                await self._bring_neighbours(commit, file)
            if (known := self._contents.get(file.hash)) is None:
                known = await self.history.read(commit.id, file.name)
                self.keep(file.hash, known)
        return known

    def keep(self, hash: str, content: bytes) -> None:
        if len(content) <= _MOST_KEPT // 4:
            self._contents.keep(hash, content, len(content))

    async def _bring_neighbours(self, commit: _Commit, file: File) -> None:
        folder = posixpath.dirname(file.name)
        near = [
            other
            for name, other in (await self.tree(commit)).items()
            if posixpath.dirname(name) == folder and other.link is None and other.size <= _SMALL
            if _is_plain(name) and self._contents.get(other.hash) is None
        ]
        near.sort(key=lambda other: (other.name < file.name, other.name))  # A loop goes on from here.
        del near[_MOST_NEIGHBOURS:]
        while sum(other.size for other in near) > _MOST_KEPT // 4:
            del near[len(near) // 2 :]
        if len(near) < 2:
            return
        to = new_folder()
        await self.history.fetch(commit.id, tuple(other.name for other in near), to)

        def read() -> dict[str, bytes]:
            found = {other.hash: (to / other.name).read_bytes() for other in near if (to / other.name).is_file()}
            shutil.rmtree(to)
            return found

        for hash, content in (await in_thread(read)).items():
            self.keep(hash, content)

    async def only(self, commit: _Commit, *shown: Patterns) -> _Commit:
        """A commit that has only what one of these lists covers of this one (A4)."""
        tree = await self.tree(commit)
        kept = {name: file for name, file in tree.items() if any(covers(some, name) for some in shown)}
        if len(kept) == len(tree):
            return commit
        result = _Commit(new_id(), [commit])
        gone = _as_few(tree.keys() - kept.keys(), kept)
        if len(gone) <= 200 and all(map(_is_plain, gone)):
            result.changes = [Remove(tuple(gone))]
        else:
            result.changes = [
                Remove(None),
                *(Copy(name, name, commit.id) for name in _as_few(kept, tree.keys() - kept)),
            ]
        result.tree = kept
        return result


class _Files:
    """The files of a commit, or of a line as it is now."""

    def __init__(self, item: _Item, at: _Commit, shown: Sequence[Patterns] | None = None) -> None:
        self.item = item
        self.at = at
        """Which commit has the files. Take it from `now`, unless it is only to read them."""
        self.shown = shown
        """What a check says that it sees or writes, as seen from the top, or None if it says nothing."""

    def now(self) -> _Commit:
        """The commit that has the files as they are now. Nothing is added to it any more."""
        self.at.is_open = False
        return self.at

    def version(self) -> _Files:
        return _Files(self.item, self.now(), self.shown)

    def fork(self) -> _Line:
        return _Line(self.item, self.now(), self.shown)

    async def entries(self, folder: str, patterns: Patterns) -> list[File]:
        tree = await self.item.tree(self.at)
        _check_folder(tree, folder)

        def find() -> list[File]:
            return trees.covered(trees.inside(tree, folder), patterns)

        return find() if len(tree) < 3000 else await in_thread(find)

    async def names(self, folder: str, patterns: Patterns) -> list[str]:
        await self.check_asked(folder, names_in(patterns))
        return [file.name for file in await self.entries(folder, patterns)]

    async def hashes(self, folder: str, patterns: Patterns) -> dict[str, str]:
        await self.check_asked(folder, names_in(patterns))
        return {file.name: file.hash for file in await self.entries(folder, patterns)}

    async def read(self, folder: str, name: str) -> bytes:
        at = self.at
        tree = await self.item.tree(at)
        real = _place(tree, folder, name, follow_last=True)
        await self.check_asked(folder, [name])
        if real not in tree:
            raise FileProblem(f"{name} is {'not a file' if _is_there(tree, real) else 'missing'}")
        return await self.item.content(at, tree[real])

    async def fetch(self, folder: str, patterns: Patterns) -> Path:
        at = self.now()
        await self.check_asked(folder, names_in(patterns))
        _check_folder(await self.item.tree(at), folder)
        to = new_folder()
        await self.item.history.fetch(await self.item.make(at), patterns, to, folder)
        return to

    async def check_asked(self, folder: str, names: Collection[str]) -> None:
        """Raise `MinicombError` when a check asks for a file by its name that it does not say that it sees (A4)."""
        if self.shown is None:
            return
        tree = await self.item.tree(self.at)
        for name in names:
            place = posixpath.normpath(posixpath.join(folder, name))
            if place != "." and not any(overlap((place,), some) for some in self.shown) and not _is_there(tree, place):
                raise MinicombError(f"this check asks for {name}, and neither its `sees` nor its `writes` covers that")


class _Line(_Files):
    """The files of a `Workspace`, and what changes them. One change or landing at a time (C6)."""

    def __init__(
        self,
        item: _Item,
        at: _Commit,
        shown: Sequence[Patterns] | None = None,
        *,
        may_change: Patterns = None,
    ) -> None:
        super().__init__(item, at, shown)
        self.base = at
        self.claims: list[Patterns] = []
        """What the calls write that run on this line, as seen from the top (C8)."""
        self._may_change = may_change
        self._lock = asyncio.Lock()

    async def write(self, folder: str, name: str, content: bytes) -> None:
        content = self.item.secrets.clean_content(content)
        file = File("", len(content), hashlib.sha256(content).hexdigest())

        def change(tree: dict[str, File]) -> Change:
            _check_folder(tree, folder)
            real = trees.real_name(tree, self.item.secrets.clean(name), folder=folder)
            trees.write(tree, real, file)
            return Write(real, content)

        await self._change(change, size=len(content))
        self.item.keep(file.hash, content)

    async def copy(self, folder: str, source: str, to: str, *, of: Files, of_folder: str) -> None:
        if isinstance(of, KeptFolder):
            await self.bring(folder, of.place(of_folder, source), to)
            return
        assert isinstance(of, _Files)
        given = None if of is self else of.now()
        theirs = await self.item.tree(given) if given else None
        await of.check_asked(of_folder, [source])

        def change(tree: dict[str, File]) -> Change:
            all = tree if theirs is None else theirs
            what = _place(all, of_folder, source)
            found = trees.pick(all, what)
            target = _place(tree, folder, self.item.secrets.clean(to))
            _check_whole(folder, target, isinstance(found, File))
            trees.put(tree, target, found)
            return Copy(what, target, given.id if given else None)

        await self._change(change, needs=[given] if given else [])

    async def bring(self, folder: str, source: Path, to: str) -> None:
        # Its content is needed now, because the pipeline may change the file when this has returned.
        async with self._lock:
            tree = await self.item.tree(self.at)
            target = _place(tree, folder, self.item.secrets.clean(to))
            _check_whole(folder, target, not source.is_dir())
            after = _Commit(new_id(), [self.now()])
            after.changes = [Bring(source, target)]
            await self._check_change(tree, await self.item.tree(after))
            self.at = after

    async def remove(self, folder: str, patterns: Patterns) -> None:
        def change(tree: dict[str, File]) -> Change:
            _check_folder(tree, folder)
            trees.remove(tree, below(folder, patterns))
            return Remove(below(folder, patterns))

        await self._change(change)

    async def run(
        self,
        folder: str,
        command: str,
        *,
        sees: Patterns,
        writes: Patterns,
        timeout_s: float | None,
        env: Mapping[str, str],
    ) -> Ran:
        return await self.item.run(Workspace(self, folder), Command(command, sees, writes, timeout_s, env))

    async def land(self, base: _Commit, end: _Commit, only: Patterns, folder: str) -> Committed:
        """Put what changed from `base` to `end` on top of this line."""
        # Calls that were started together have now all begun, so none of them starts from what another one landed (C7).
        await asyncio.sleep(0)
        async with self._lock:
            onto = await self.item.make(self.now())
            if base.id == end.id:
                return Committed(onto)
            ids = [await self.item.make(commit) for commit in (base, end)]
            done = await self.item.history.land(onto, *ids, new_id(), only=only, folder=folder)
            if done.commit != onto:
                self.at = _Commit(done.commit)
            return done

    async def _change(
        self, change: Callable[[dict[str, File]], Change], *, needs: Sequence[_Commit] = (), size: int = 0
    ) -> None:
        """Collect a change. `change` does it to the files that the line has, or raises."""
        async with self._lock:
            before = await self.item.tree(self.at)
            after = dict(before)
            done = change(after)
            if after == before:
                return
            await self._check_change(before, after)
            if not self.at.is_open:
                self.at = _Commit(new_id(), [self.at], is_open=True)
            self.at.changes.append(done)
            self.at.needs += needs
            self.at.size += size
            self.at.tree = after
            if self.at.size > _MOST_COLLECTED:
                await self.item.make(self.at)

    async def _check_change(self, before: Tree, after: Tree) -> None:
        """Raise when the pipeline's own code changes what its step may not write (A3)."""
        if self._may_change is None:
            return
        wrong = [
            name
            for name, file in (await self.item.tree(self.base)).items()
            if after.get(name) != before.get(name) and after.get(name) != file and not covers(self._may_change, name)
        ]
        if wrong:
            raise MinicombError(
                f"this step changes {', '.join(sorted(wrong)[:5])}, which was there when it began and which its "
                "`writes` does not cover; add it there, or change it in a fork"
            )


# For the engine and the pipeline side. Each `Workspace` and `Version` here is of one item, on a line of this module.


def main_workspace(history: History, at: CommitId, *, secrets: Secrets, repeat: Repeat, run: Run) -> Workspace:
    """The workspace of an item, which starts from the commit `at`. `run` does what its `run` is asked, and that of
    every workspace that comes from it, by calling `run_command` on a branch."""
    return Workspace(_Line(_Item(history, secrets, repeat, run), _Commit(at)))


@contextmanager
def claiming(ws: Workspace, *writes: Patterns) -> Iterator[None]:
    """Say what a call writes on `ws` while it runs, in lists that are each judged by themselves. Raise `WorkspaceBusy`
    when another call that still runs there may write the same (C8)."""
    line, mine = _line(ws), [below(ws.folder, some) for some in writes]
    for other in line.claims:
        if any(overlap(some, other) for some in mine):
            what = "everything" if other is None else ", ".join(other)
            raise WorkspaceBusy(
                f"a call that still runs may write the same files: it writes {what}; say with `writes` what each of "
                "them writes, or give each its own fork"
            )
    line.claims += mine
    try:
        yield
    finally:
        for some in mine:
            line.claims.remove(some)


async def branch(
    files: Workspace | Version, *, sees: Patterns = None, writes: Patterns = None, may_change: Patterns = None
) -> Workspace:
    """A workspace on a line of its own, from where this one stands when the call begins, before anything is awaited
    (C7).

    With `sees`, it is for a check, and starts from a commit that has only what `sees` and `writes` cover (A4). Then
    `writes` None covers nothing. With `may_change`, it is for a step, and the pipeline's own code may change nothing
    else that is there now (A3)."""
    source, folder = _files(files), files.folder
    at, shown = source.now(), source.shown
    if sees is not None:
        shown = below(folder, sees), below(folder, () if writes is None else writes)
        at = await source.item.only(at, *shown)
    return Workspace(_Line(source.item, at, shown, may_change=below(folder, may_change)), folder)


async def land(mine: Workspace, ws: Workspace, *, only: Patterns = None) -> Committed:
    """Put what changed on the branch `mine` since it began on top of `ws` (C4, C5), or the part that `only` covers."""
    line = _line(mine)
    return await _line(ws).land(line.base, line.now(), only, ws.folder)


async def land_commits(ws: Workspace, base: CommitId, end: CommitId, *, only: Patterns = None) -> Committed:
    """The same for a call that ended before, or for a turn of it."""
    return await _line(ws).land(_Commit(base), _Commit(end), only, ws.folder)


async def commits(mine: Workspace) -> tuple[CommitId, CommitId]:
    """Where a branch began and where it stands. Both commits are there."""
    line = _line(mine)
    end = line.now()
    return await line.item.make(line.base), await line.item.make(end)


async def commit_of(files: Workspace | Version) -> CommitId:
    """The commit that has these files. It is there."""
    source = _files(files)
    return await source.item.make(source.now())


def version_at(ws: Workspace, commit: CommitId, folder: str = ".") -> Version:
    """A commit of the item that `ws` belongs to, as the pipeline sees it."""
    return Version(_Files(_line(ws).item, _Commit(commit)), folder)


async def entries(files: Workspace | Version, patterns: Patterns = None) -> Sequence[File]:
    """The files and links that the patterns cover, sorted, with names relative to the folder of `files`."""
    source = _source(files)
    if isinstance(source, _Files):
        return await source.entries(files.folder, patterns)
    top = source.path / files.folder
    return await in_thread(
        lambda: [File(name, *content_of(top / name)) for name in files_and_links(top) if covers(patterns, name)]
    )


async def digest(files: Workspace | Version, patterns: Patterns = None) -> str:
    """A hash of what `entries` gives. The same files have the same one, wherever they are (C3)."""
    return trees.digest_of(await entries(files, patterns))


async def missing(ws: Workspace, patterns: Patterns, *, onto: Workspace | None = None) -> list[str]:
    """The plain names among the patterns, as they are written there, with which there is no file, and no folder with a
    file in it. A link counts if what it leads to is there. With `onto`, that is where `ws` is about to land what the
    patterns cover, and the answer is for afterwards (A6)."""
    names = names_in(patterns)
    if not names:
        return []
    line, folder = _line(ws), ws.folder
    tree = await line.item.tree(line.at)
    if onto:
        base, outer = await line.item.tree(line.base), await line.item.tree(_line(onto).at)
        tree = trees.land(outer, base, tree, patterns, folder).tree

    def is_there(name: str) -> bool:
        try:
            return _is_there(tree, _place(tree, folder, name, follow_last=True))
        except FileProblem:
            return False

    return [pattern for pattern in patterns or () if pattern.rstrip("/") in names and not is_there(pattern)]


async def run_command(mine: Workspace, command: Command) -> Ran:
    """Run a command in a view of its own of the branch `mine`, and land there what it may write. When something breaks
    off, it runs again from the start, in a new view."""

    async def run() -> Ran:
        view = await open_view(mine, sees=command.sees, writes=command.writes, env=command.env)
        try:
            ended = await view.exec(command.command, timeout_s=command.timeout_s)
            done = await view.keep()
        finally:
            await view.close()
        names = done.changed.first, done.put_back.first, done.left_out.first
        return Ran(ended.exit_code, ended.stdout, ended.stderr, *names)

    return await _line(mine).item.repeat(run)


async def open_view(
    ws: Workspace,
    *,
    sees: Patterns = None,
    writes: Patterns = None,
    evidence: Patterns = (),
    sandbox: str = "default",
    reading: Mapping[str, Path | Version | Workspace] | None = None,
    env: Mapping[str, str] | None = None,
) -> OpenView:
    """A view of `ws` as it is now, for an agent or a command. Close it."""
    line = _line(ws)
    at = line.now()
    await line.check_asked(ws.folder, names_in(sees))
    beside = {name: await _reading(files) for name, files in (reading or {}).items()}
    spec = ViewSpec(sees, writes, evidence, ws.folder, sandbox, beside, dict(env or {}))
    return OpenView(line, at, spec, await line.item.history.open(await line.item.make(at), spec))


class OpenView:
    """A view of a workspace, from one turn to the next. What a turn may write lands on the workspace."""

    def __init__(self, line: _Line, at: _Commit, spec: ViewSpec, view: View) -> None:
        self._line = line
        self._spec = spec
        self._view = view
        self._base = at
        """The commit from which this turn started."""
        self._at = at.id
        """The commit that the view shows, before what the turn does."""
        self._is_used = False
        """Whether something ran since the last commit."""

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
        """As `View.exec`."""
        self._is_used = True
        return await self._view.exec(command, cwd=cwd, env=env, stdin=stdin, timeout_s=timeout_s, on_output=on_output)

    async def update(self) -> None:
        """Begin a turn: show the workspace as it is now. What a turn did that nobody ended is dropped."""
        now = self._line.now()
        if self._is_used:
            await self.pause()
        self._base = now
        if self._at != await self._line.item.make(now):
            await self._view.move(now.id)
            self._at = now.id

    async def pause(self) -> Committed:
        """End what the turn runs, and make a commit of what it did, which does not land yet. The turn can go on."""
        done = await self._view.commit(new_id())
        self._at, self._is_used = done.commit, False
        return done

    async def keep(self) -> Committed:
        """End the turn, and land what changed since `update`. The names are those of `View.commit`."""
        done = await self.pause()
        await self._line.land(self._base, _Commit(done.commit), None, self._spec.folder)
        return done

    async def close(self) -> None:
        """End what still runs. Closing twice is fine."""
        await self._view.close()


async def _reading(files: Path | Version | Workspace) -> Path | Reading:
    if isinstance(files, Path):
        return files
    source = _source(files)
    if isinstance(source, KeptFolder):
        return source.path / files.folder
    return Reading(await commit_of(files), files.folder)


def _source(files: Workspace | Version) -> _Files | KeptFolder:
    source = files.source if isinstance(files, Version) else files.line
    assert isinstance(source, _Files | KeptFolder)
    return source


def _files(files: Workspace | Version) -> _Files:
    source = _source(files)
    if isinstance(source, KeptFolder):
        raise MinicombError(f"{source.path} is a folder of the record, and not a version of the workspace")
    return source


def _line(ws: Workspace) -> _Line:
    assert isinstance(ws.line, _Line)
    return ws.line


# Names


def _place(tree: Tree, folder: str, name: str, *, follow_last: bool = False) -> str:
    """Where `name` of `folder` is, as seen from the top. `.` is the folder itself."""
    _check_folder(tree, folder)
    if posixpath.normpath(name) == ".":
        return folder
    return trees.real_name(tree, name, folder=folder, follow_last=follow_last)


def _check_folder(tree: Tree, folder: str) -> None:
    """Raise when `at` was given what is a file or a link by now, or is in one."""
    if any(place in tree for place in (*trees.around(folder), folder)):
        raise FileProblem(f"{folder} is not a folder")


def _check_whole(folder: str, target: str, is_file: bool) -> None:
    if target == folder and is_file:
        raise FileProblem("a file cannot take the place of the whole folder")


def _is_there(tree: Tree, place: str) -> bool:
    """Whether a file or a link has this name, or a folder with something in it."""
    return place in tree or any(name.startswith(f"{place}/") for name in tree)


def _is_plain(name: str) -> bool:
    """Whether this name is a pattern that covers nothing else."""
    return "*" not in name and not name.startswith("!")


def _as_few(names: Collection[str], others: Collection[str]) -> list[str]:
    """The files and folders that together are exactly `names`, where `others` are all the rest."""
    mixed = trees.folders_of(others)
    return sorted({next((way for way in trees.around(name) if way not in mixed), name) for name in names})
