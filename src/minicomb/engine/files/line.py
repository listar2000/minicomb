"""The line that a workspace stands on: where it is, what changes it, and what lands on it.

A line is a row of commits of one item, and its end is what the workspace shows. A step, a loop, a check and a command
each work on a line of their own, a branch, and what they did lands on the line that they came from. The rules that the
numbers name are in contributing/history.md.

What a pipeline's code changes is collected (C10): the line knows at once which files it then has, or that it cannot be
done, and the commit is made when somebody needs it. So a hundred writes are one commit.
"""

from __future__ import annotations

import asyncio
import posixpath
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import NamedTuple

from minicomb.engine.files import trees
from minicomb.engine.files.history import Bring, Change, Copy, Reading, Remove, View, ViewSpec, Write
from minicomb.engine.files.home import History
from minicomb.engine.files.trees import CommitId, Committed, File, Tree, new_id
from minicomb.errors import FileProblem, MinicombError, WorkspaceBusy
from minicomb.folders import content_of, files_and_links, new_folder
from minicomb.patterns import Patterns, below, covers, names_in, overlap
from minicomb.protocols import ExecResult
from minicomb.waiting import Repeat, in_thread
from minicomb.workspace import Files, KeptFolder, Ran, Version, Workspace

_QUICK = 1_000_000
"""How much of a text is encoded in one go."""

type OnMade = Callable[[Committed], None]


@dataclass(frozen=True)
class Command:
    """What `ws.run` was asked to do. The patterns are relative to the workspace."""

    command: str
    sees: Patterns = None
    writes: Patterns = ()
    timeout_s: float | None = None
    env: Mapping[str, str] = field(default_factory=dict)


type Run = Callable[[Workspace, Command], Awaitable[Ran]]


@dataclass(frozen=True)
class _Item:
    """What all lines of an item share."""

    history: History
    repeat: Repeat
    run: Run
    on_made: Callable[[], OnMade]
    """Called when a commit of the pipeline's own code begins, for what is to be told about it once it is there."""


@dataclass(frozen=True)
class _Limit:
    """What a check gets of the files."""

    shown: Sequence[Patterns]
    """What it says that it sees and writes, as seen from the top."""
    hidden: Collection[str]
    """The other files that were there."""


class _Files:
    """The files of a commit, or of a line as it is now."""

    def __init__(self, item: _Item, at: CommitId, limits: Sequence[_Limit] = ()) -> None:
        self.item = item
        self.at = at
        """The last commit. Take it from `now`, unless it is the one of a version."""
        self.limits = limits
        """That of the check that has the files, and that of each check around it."""

    def now(self) -> CommitId:
        """The commit that has the files as they are now."""
        return self.at

    async def tree(self) -> Tree:
        """The files as they are now."""
        return await self.item.history.tree(self.at)

    def version(self) -> _Files:
        return _Files(self.item, self.now(), self.limits)

    def fork(self) -> _Line:
        return _Line(self.item, self.now(), self.limits)

    async def names(self, folder: str, patterns: Patterns) -> list[str]:
        return [file.name for file in await self._find(folder, patterns)]

    async def hashes(self, folder: str, patterns: Patterns) -> dict[str, str]:
        return {file.name: file.hash for file in await self._find(folder, patterns)}

    async def _find(self, folder: str, patterns: Patterns) -> list[File]:
        tree = await self.tree()
        self.check_asked(tree, folder, patterns)
        return await _covered(tree, folder, patterns)

    async def read(self, folder: str, name: str) -> bytes:
        tree = await self.tree()
        real = _place(tree, folder, name, follow_last=True)
        self.check_asked(tree, folder, (posixpath.normpath(name),))
        if real not in tree:
            raise FileProblem(f"{name} is {'not a file' if _is_there(tree, real) else 'missing'}")
        return await self.item.history.content(tree, tree[real])

    async def fetch(self, folder: str, patterns: Patterns) -> Path:
        at = self.now()
        tree = await self.item.history.tree(at)
        self.check_asked(tree, folder, patterns)
        trees.check_folder(tree, folder)
        to = new_folder()
        await self.item.history.fetch(at, patterns, to, folder)
        return to

    def check_asked(self, tree: Tree, folder: str, patterns: Patterns) -> None:
        """Raise `MinicombError` when a check finds nothing that it asks for, because it says neither that it sees nor
        that it writes what is there (A4)."""
        if not self.limits:
            return
        everything = patterns is None or "." in patterns
        for pattern in [None] if everything else [(some,) for some in patterns if not some.startswith("!")]:
            asked = below(folder, pattern)
            if asked is None or any(covers(asked, name) for name in tree):
                continue
            for limit in self.limits:
                is_shown = any(overlap(asked, some) for some in limit.shown)
                if not is_shown and any(covers(asked, name) for name in limit.hidden):
                    raise MinicombError(
                        f"this check asks for {asked[0]}, which is there, and its `sees` and `writes`, or those of a "
                        "check around it, do not cover that"
                    )


class _Line(_Files):
    """The files of a `Workspace`, and what changes them. One change or landing at a time (C6)."""

    def __init__(
        self,
        item: _Item,
        at: CommitId,
        limits: Sequence[_Limit] = (),
        *,
        may_change: Patterns = None,
    ) -> None:
        super().__init__(item, at, limits)
        self.base = at
        self.claims: list[Patterns] = []
        """What the calls write that run on this line, as seen from the top (C8)."""
        self._may_change = may_change
        self._open: tuple[Tree, Tree, OnMade] | None = None
        """The files of the last commit, those now if they differ, and who is told when there is a commit of them."""
        self._lock = asyncio.Lock()
        self._has_ended = False

    def now(self) -> CommitId:
        if self._open:
            before, after, told = self._open
            made = self.item.history.make(self.at, before, after, new_id())
            self.at, self._open = made.commit, None
            told(made)
        return self.at

    async def tree(self) -> Tree:
        return self._open[1] if self._open else await super().tree()

    async def end(self) -> None:
        """Let nothing change this line any more. A change that has begun is part of it."""
        self._has_ended = True
        async with self._lock:
            pass

    def check_open(self) -> None:
        if self._has_ended:
            raise MinicombError(
                "this workspace belongs to a step or check that has ended, so a change of it would be lost; work on a "
                "`fork()` of it, or on the workspace that you have"
            )

    @asynccontextmanager
    async def _changing(self) -> AsyncIterator[None]:
        async with self._lock:
            self.check_open()
            yield

    async def write(self, folder: str, name: str, content: str | bytes) -> None:
        def change(tree: Tree) -> Change:
            trees.check_folder(tree, folder)
            real = trees.real_name(tree, name, folder=folder)
            return Write(real, _encoded(name, content) if isinstance(content, str) else content)

        await self._change(change)

    async def copy(self, folder: str, source: str, to: str, *, of: Files, of_folder: str) -> None:
        if isinstance(of, KeptFolder):
            await self.bring(folder, of.place(of_folder, source), to)
            return
        assert isinstance(of, _Files)
        if of.item is not self.item:
            raise MinicombError(_OF_ANOTHER)
        given = None if of is self else of.now()
        theirs = await self.item.history.tree(given) if given else None

        def change(tree: Tree) -> Change:
            all = tree if theirs is None else theirs
            of.check_asked(all, of_folder, (posixpath.normpath(source),))
            what = _place(all, of_folder, source)
            target = _place(tree, folder, to)
            _check_whole(folder, target, isinstance(trees.pick(all, what), File))
            return Copy(what, target, given)

        await self._change(change)

    async def bring(self, folder: str, source: Path, to: str) -> None:
        def change(tree: Tree) -> Change:
            target = _place(tree, folder, to)
            _check_whole(folder, target, not source.is_dir())
            return Bring(source, target)

        await self._change(change)

    async def remove(self, folder: str, patterns: Patterns) -> None:
        def change(tree: Tree) -> Change:
            trees.check_folder(tree, folder)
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

    async def land(self, base: CommitId, end: CommitId, only: Patterns, folder: str) -> Committed:
        """Put what changed from `base` to `end` on top of this line."""
        async with self._changing():
            onto = self.now()
            if base == end:
                return Committed(onto, parent=onto)
            done = await self.item.history.land(onto, base, end, new_id(), only=only, folder=folder)
            self.at = done.commit
            return replace(done, parent=onto, lands=None if done.commit in (onto, end) else end)

    async def _change(self, change: Callable[[Tree], Change]) -> None:
        """Collect a change. `change` says what it is for the files that the line has, or raises."""
        async with self._changing():
            before = await self.tree()
            after = await self.item.history.edit(before, change(before))
            if after == before:
                return
            await self._check_change(before, after)
            last, _, told = self._open or (before, after, self.item.on_made())
            self._open = last, after, told

    async def _check_change(self, before: Tree, after: Tree) -> None:
        """Raise when the pipeline's own code changes what its step may not write (A3)."""
        if self._may_change is None:
            return
        wrong = [
            name
            for name, file in (await self.item.history.tree(self.base)).items()
            if after.get(name) != before.get(name) and after.get(name) != file and not covers(self._may_change, name)
        ]
        if wrong:
            raise MinicombError(
                f"this step changes {', '.join(sorted(wrong)[:5])}, which was there when it began and which its "
                "`writes` does not cover; add it there, or change it in a fork"
            )


# For the engine and the pipeline side. Each `Workspace` and `Version` here is of one item, on a line of this module.


def main_workspace(
    history: History, at: CommitId, *, repeat: Repeat, run: Run, on_made: Callable[[], OnMade]
) -> Workspace:
    """The workspace of an item, which starts from the commit `at`. `run` does what its `run` is asked, and that of
    every workspace that comes from it, by calling `run_command` on a branch. `on_made` is called when the pipeline's
    own code begins to change files, and what it returns gets the commit of these changes."""
    return Workspace(_Line(_Item(history, repeat, run, on_made), at))


@contextmanager
def claiming(ws: Workspace, *writes: Patterns) -> Iterator[None]:
    """Say what a call writes on `ws` while it runs, in lists that are each judged by themselves. Raise `WorkspaceBusy`
    when another call that still runs there may write the same (C8)."""
    line, mine = _line(ws), [below(ws.folder, some) for some in writes]
    line.check_open()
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
    at, limits = source.now(), source.limits
    if sees is not None:
        shown = below(folder, sees), below(folder, () if writes is None else writes)
        whole = await source.item.history.tree(at)
        kept = {name: file for name, file in whole.items() if any(covers(some, name) for some in shown)}
        if hidden := whole.keys() - kept.keys():
            at = source.item.history.make(at, whole, kept, new_id()).commit
        limits = (_Limit(shown, hidden), *limits)
    return Workspace(_Line(source.item, at, limits, may_change=below(folder, may_change)), folder)


async def end(mine: Workspace) -> None:
    """Refuse every change of a branch from now on, because its step or check is over. Its files can still be read."""
    await _line(mine).end()


async def land(mine: Workspace, ws: Workspace, *, only: Patterns = None) -> Committed:
    """Put what changed on the branch `mine` since it began on top of `ws` (C4, C5), or the part that `only` covers."""
    line = _line(mine)
    return await _line(ws).land(line.base, line.now(), only, ws.folder)


async def land_commits(ws: Workspace, base: CommitId, end: CommitId, *, only: Patterns = None) -> Committed:
    """The same for a call that ended before, or for a reply of it."""
    return await _line(ws).land(base, end, only, ws.folder)


def commits(mine: Workspace) -> tuple[CommitId, CommitId]:
    """The commit where a branch began, and the one where it stands."""
    line = _line(mine)
    return line.base, line.now()


def commit_of(files: Workspace | Version) -> CommitId:
    """The commit that has these files."""
    return _files(files).now()


def version_at(ws: Workspace, commit: CommitId, folder: str = ".") -> Version:
    """A commit of the item that `ws` belongs to, as the pipeline sees it."""
    return Version(_Files(_line(ws).item, commit), folder)


async def entries(files: Workspace | Version, patterns: Patterns = None) -> Sequence[File]:
    """The files and links that the patterns cover, sorted, with names relative to the folder of `files`."""
    source = _source(files)
    if isinstance(source, _Files):
        return await _covered(await source.tree(), files.folder, patterns)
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
    tree = await line.tree()
    if onto:
        base, outer = await line.item.history.tree(line.base), await _line(onto).tree()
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
    evidence: Sequence[Patterns] = (),
    reading: Mapping[str, Path | Version | Workspace] | None = None,
    env: Mapping[str, str] | None = None,
    privileged: bool = False,
    name: str | None = None,
) -> OpenView:
    """A view of `ws` as it is now, for an agent or a command. Close it. With a `name`, it may be one that came with a
    save, and that shows what its agent had last."""
    line = _line(ws)
    at = line.now()
    line.check_asked(await line.item.history.tree(at), ws.folder, sees)
    beside = {name: _reading(files, ws) for name, files in (reading or {}).items()}
    spec = ViewSpec(sees, writes, evidence, ws.folder, beside, dict(env or {}), privileged, name)
    opened = OpenView(line, spec, await line.item.history.open(at, spec))
    if opened.is_found:  # What its agent did last is in no commit yet.
        await opened.pause()
    return opened


def check_own(files: Workspace | Version, ws: Workspace) -> None:
    """Raise `MinicombError` when files are not of the item that `ws` belongs to."""
    if _files(files).item is not _line(ws).item:
        raise MinicombError(_OF_ANOTHER)


_OF_ANOTHER = (
    "a workspace or version of another item was given, and an item can use only its own; give the files as a `Path` on "
    "this computer instead"
)


class SavedAnswer(NamedTuple):
    """A reply of an agent, as its view keeps it (V3)."""

    number: int
    """How many there were before it in the session."""
    asked: str
    """A hash of what it answers."""
    base: CommitId
    """The files that it began with."""
    end: CommitId | None = None
    """None for the last one, which is at what the view shows."""
    text: str | None = None
    """None as long as the agent works on it."""
    unfinished: str = ""
    """Why it is not a whole reply."""


class OpenView:
    """A view of a workspace, from one reply to the next. What a reply may write lands on the workspace."""

    def __init__(self, line: _Line, spec: ViewSpec, view: View) -> None:
        self._line = line
        self._spec = spec
        self._view = view
        self._base = self._at = view.at
        """The commit from which this reply started, and the one that the view shows, before what the reply does."""
        self._is_used = False
        """Whether something ran since the last commit."""
        self.is_found = view.memo is not None
        """Whether it came with a save."""
        self._answers = [SavedAnswer(*answer) for answer in view.memo or ()]
        if self._answers and self._answers[-1].text is not None:
            self._answers[-1] = self._answers[-1]._replace(end=view.at)

    async def exec(
        self,
        command: str,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        stdin: str | None = None,
        timeout_s: float | None = None,
        on_output: Callable[[str], None] | None = None,
        relay: str | None = None,
    ) -> ExecResult:
        """As `View.exec`."""
        self._is_used = True
        return await self._view.exec(
            command, cwd=cwd, env=env, stdin=stdin, timeout_s=timeout_s, on_output=on_output, relay=relay
        )

    async def begin(self, number: int, asked: str, *, any_half: bool = False) -> tuple[SavedAnswer, Committed] | None:
        """Begin a reply: show the workspace as it is now. What a reply did that nobody ended is dropped.

        But if the view came with a save and has a reply with this number, to the same (`asked`) and with the same
        files, that one counts. If the agent had finished it, its changes land again, and this returns it with them.
        Otherwise the agent finds what it had done, with `any_half` also when it was asked something else (V3)."""
        if self._is_used:
            await self.pause()
        now = shown = self._line.now()
        history, folder = self._line.item.history, self._spec.folder
        for earlier in self._answers:
            if earlier.number != number or (earlier.asked != asked and (earlier.end or not any_half)):
                continue
            if not await history.shows_same(earlier.base, now, self._spec):
                continue
            with suppress(WorkspaceBusy):  # Then the checks have written anew what it had changed.
                if earlier.end:
                    return earlier, await self._line.land(earlier.base, earlier.end, None, folder)
                shown = (await history.land(now, earlier.base, self._at, new_id(), folder=folder)).commit
        before = [answer for answer in self._answers if answer.number < number and answer.end]
        self._answers = [*before, SavedAnswer(number, asked, now)]
        await self._view.move(shown, self._answers)
        self._base, self._at = now, shown
        return None

    async def pause(self) -> Committed:
        """End what the reply runs, and make a commit of what it did, which does not land yet. The reply can go on."""
        return await self._commit()

    async def keep(self, text: str = "", unfinished: str = "") -> Committed:
        """End the reply, and land what changed since `begin`, also before a `pause`. `text` and `unfinished` are what
        the agent answered."""
        if self._answers:
            self._answers[-1] = self._answers[-1]._replace(text=text, unfinished=unfinished)
        done = await self._commit(self._answers or None)
        if self._answers:
            self._answers[-1] = self._answers[-1]._replace(end=done.commit)
        landed = await self._line.land(self._base, done.commit, None, self._spec.folder)
        return replace(landed, put_back=done.put_back, left_out=done.left_out)

    async def close(self) -> None:
        """End what still runs. Closing twice is fine."""
        await self._view.close()

    async def leave(self) -> None:
        """The same, but with a name, a later start of the item finds the view again."""
        await self._view.leave()

    async def _commit(self, memo: Sequence[SavedAnswer] | None = None) -> Committed:
        done = await self._view.commit(new_id(), memo)
        self._at, self._is_used = done.commit, False
        return done


def _reading(files: Path | Version | Workspace, ws: Workspace) -> Path | Reading:
    if isinstance(files, Path):
        return files
    source = _source(files)
    if isinstance(source, KeptFolder):
        return source.path / files.folder
    check_own(files, ws)
    return Reading(commit_of(files), files.folder)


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


def _encoded(name: str, text: str) -> bytes:
    try:
        return b"".join(text[at : at + _QUICK].encode() for at in range(0, len(text), _QUICK))
    except UnicodeEncodeError as error:  # Models write half an emoji in JSON.
        half = error.object[error.start]
        raise FileProblem(f"{name} cannot be written, because {half!r} in its text is no whole character") from None


def _place(tree: Tree, folder: str, name: str, *, follow_last: bool = False) -> str:
    """Where `name` of `folder` is, as seen from the top. `.` is the folder itself."""
    trees.check_folder(tree, folder)
    if posixpath.normpath(name) == ".":
        return folder
    return trees.real_name(tree, name, folder=folder, follow_last=follow_last)


async def _covered(tree: Tree, folder: str, patterns: Patterns) -> list[File]:
    """What the patterns cover in `folder`, sorted, with names relative to it."""
    trees.check_folder(tree, folder)

    def find() -> list[File]:
        return trees.covered(trees.inside(tree, folder), patterns)

    return find() if len(tree) < 3000 else await in_thread(find)


def _check_whole(folder: str, target: str, is_file: bool) -> None:
    if target == folder and is_file:
        raise FileProblem("a file cannot take the place of the whole folder")


def _is_there(tree: Tree, place: str) -> bool:
    """Whether a file or a link has this name, or a folder with something in it."""
    return place in tree or any(name.startswith(f"{place}/") for name in tree)
