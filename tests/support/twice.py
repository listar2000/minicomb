"""An item that is kept twice: in a real history, and in the model of the rules. Each operation is done in both, and
they have to agree."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import os
import re
import shlex
import tarfile
import tempfile
import time
import warnings
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol

import pytest

from minicomb.engine import history as real
from minicomb.engine.history import ViewSpec
from minicomb.engine.home import History
from minicomb.engine.trees import CommitId, digest_of, new_id
from minicomb.errors import FileProblem, TransientError, WorkspaceBusy
from tests.support import model
from tests.support.model import File, Link, Patterns, Pipe, Tree

KEY = "a-key-that-no-commit-may-keep"
"""Every history in these tests knows it (W9)."""


class Maker(Protocol):
    """How the tests get a history. Each implementation has one."""

    own_system: bool
    """Whether each view has a system of its own. A folder that stands for a sandbox does not."""

    keeps: bool
    """Whether a history that was closed can go on. Not without saves, if it is on a machine."""

    crash: Callable[[History], Awaitable[None]] | None
    """Kill what works for this history outside this process, in the middle of what it does. It has to go on by
    itself. None if there is nothing."""

    async def lose(self, history: History) -> float:
        """End its machines without a warning, and say when its last save began, as `time.monotonic` counts. A commit
        that was there a second before that is in the save."""
        ...

    async def outside(self, history: History, command: str) -> str:
        """The output of a command that runs where the views of this history run, but in none of them."""
        ...

    async def make(self, record: Path, on_lost: Callable[[str], None] = ...) -> History:
        """The history of the item with this folder. If the folder had one already, it goes on."""
        ...


async def repeat[T](operation: Callable[[], Awaitable[T]]) -> T:
    """As the engine does it: again and again, for a while."""
    for wait in (0.1, 0.5, 2, 5):
        try:
            return await operation()
        except TransientError:
            await asyncio.sleep(wait)
    return await operation()


async def cut_off(work: Awaitable[object], after: float = 0) -> None:
    """Cancel it after so many seconds, if it is not done."""
    task = asyncio.ensure_future(work)
    await asyncio.wait([task], timeout=after)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


LEFT = {
    "in the background": "({loop}) > /dev/null 2>&1 &",
    "with nohup": "nohup bash -c {quoted} > /dev/null 2>&1 &",
    "in a session of its own": "(setsid bash -c {quoted} &) > /dev/null 2>&1",
    "without an environment": "(env -i setsid bash -c {quoted} &) > /dev/null 2>&1",
    "forking without pause": "(env -i setsid bash -c {forks} - {forks} $(($(date +%s) + 30)) &) > /dev/null 2>&1",
}
"""How a command may leave something running."""


async def change(history: History, at: CommitId, *changes: real.Change, id: CommitId = "") -> CommitId:
    """A commit with these changes, one after the other, as the line makes one of what the pipeline's own code does."""
    after = before = await history.tree(at)
    for each in changes:
        after = await history.edit(after, each)
    return history.make(at, before, after, id or new_id()).commit


def left_running(act: str, how: str) -> str:
    """A command that leaves something running that does this over and over. It ends by itself after half a minute, in
    case nobody ends it."""
    loop = f"while [ $SECONDS -lt 30 ]; do {act}; sleep 0.002; done"
    forks = f'[ $(date +%s) -lt $2 ] && {{ i=$$; {act}; env -i setsid bash -c "$1" - "$1" $2 & }}'
    return LEFT[how].format(loop=loop, quoted=shlex.quote(loop), forks=shlex.quote(forks)) + "\n"


def tree(files: Mapping[str, str | File | Link]) -> Tree:
    """`{"a.txt": "text", "run": File(b"text", executable=True), "to": Link("a.txt")}` as the files of a commit."""
    return {name: File(what.encode()) if isinstance(what, str) else what for name, what in files.items()}


def cleaned(files: Tree) -> Tree:
    """What gets into a commit of what somebody made: no key, no name with one, and no pipe."""
    return model.without(KEY.encode(), {name: what for name, what in files.items() if not isinstance(what, Pipe)})


@dataclass
class Item:
    history: History
    trees: dict[CommitId, Tree] = field(default_factory=dict)
    """What each commit has to hold."""
    seen: dict[CommitId, float] = field(default_factory=dict)
    """When each of them was found to be complete, as `time.monotonic` counts."""
    uncertain: dict[CommitId, dict[str, bytes]] = field(default_factory=dict)
    """Files of which only the kind of their lines is known, because a process went on writing until the commit."""
    digests: dict[frozenset[tuple[str, File | Link]], str] = field(default_factory=dict)

    async def begin(self, files: Tree) -> CommitId:
        with tempfile.TemporaryDirectory() as folder:
            lay_out(files, Path(folder))
            commit = await self.history.begin(Path(folder), new_id())
        self.trees[commit] = cleaned(files)
        await self.check(commit)
        return commit

    async def change(self, at: CommitId, *changes: real.Change) -> CommitId:
        try:
            expected = self._changed(self.trees[at], changes)
        except model.Refused:
            with pytest.raises(FileProblem):
                await change(self.history, at, *changes)
            raise
        id = await change(self.history, at, *changes)
        self.trees[id] = expected
        await self.check(id)
        return id

    async def land(
        self, onto: CommitId, base: CommitId, end: CommitId, *, only: Patterns = None, folder: str = "."
    ) -> CommitId:
        id = new_id()
        try:
            expected = model.land(self.trees[onto], self.trees[base], self.trees[end], only, folder)
        except model.Busy:
            with pytest.raises(WorkspaceBusy):
                await self.history.land(onto, base, end, id, only=only, folder=folder)
            assert await self.history.has([id]) == [False], "a landing that raised left a commit"
            raise
        self.trees[id] = expected.commit
        told = await self.history.land(onto, base, end, id, only=only, folder=folder)
        compare_all_names(told, expected)
        if not expected.changed:
            assert told.commit == onto, "nothing landed, so it has to be the commit from before"
        elif onto == base and expected.commit == self.trees[end]:
            assert told.commit == end, "all of it landed on its own base, so it has to be the end itself"
        else:
            assert told.commit == id
        if told.commit != id:
            del self.trees[id]
        await self.check(told.commit)
        return told.commit

    async def open(
        self,
        at: CommitId,
        sees: Patterns = None,
        writes: Patterns = (),
        evidence: Sequence[Patterns] = (),
        folder: str = ".",
        **more: object,
    ) -> View:
        view = await self.history.open(at, ViewSpec(sees, writes, evidence, folder, **more))
        shown = model.View(self.trees[at], sees, writes, evidence, folder, lambda files: cleaned(files))
        opened = View(self, view, shown, at)
        await opened.check()
        assert not opened.twins, f"W6: these names are one file with another name: {opened.twins}"
        return opened

    async def check(self, commit: CommitId) -> None:
        """Compare the names, contents, modes and links of a commit."""
        found = {file.name: file for file in await self.history.files(commit)}
        for name, line in self.uncertain.pop(commit, {}).items():
            self.trees[commit][name] = check_written(line, File(await self.history.read(commit, name)))
        expected = {file.name: file for file in as_files(self.trees[commit])}
        different = {
            name: (found.get(name), expected.get(name))
            for name in sorted(found.keys() | expected.keys())
            if found.get(name) != expected.get(name)
        }
        assert not different, f"the commit differs in (found, expected): {different}"
        self.seen.setdefault(commit, time.monotonic())

    async def check_digest(self, commit: CommitId, patterns: Patterns = None) -> None:
        """C3: equal files have the same digest, and others another one."""
        covered = {name: what for name, what in self.trees[commit].items() if model.covers(patterns, name)}
        digest = digest_of(await self.history.files(commit, patterns))
        content = frozenset(covered.items())
        assert self.digests.setdefault(content, digest) == digest, "the same files have two digests"
        assert len(set(self.digests.values())) == len(self.digests), "different files have the same digest"

    def _changed(self, files: Tree, changes: Sequence[real.Change]) -> Tree:
        for change in changes:
            match change:
                case real.Write(name, content):
                    files = model.write(files, name, content)
                case real.Copy(source, to, of):
                    files = model.replace(files, to, model.pick(self.trees[of] if of else files, source))
                case real.Bring(source, to):
                    files = model.replace(files, to, look_at(source))
                case real.Remove(patterns):
                    files = model.remove(files, patterns)
            if any(KEY in name for name in files):
                raise model.Refused
            files = cleaned(files)
        return files


@dataclass
class View:
    """A view, and what the model says that it shows."""

    item: Item
    view: real.View
    model: model.View
    commit: CommitId
    """Where it stands."""
    folders: set[str] = field(default_factory=set)
    """All that were there when it was last looked at."""
    twins: set[str] = field(default_factory=set)
    """Second names of a file that has another name there."""
    writers: dict[str, bytes] = field(default_factory=dict)
    """Files that a process in the background goes on writing, and with what each of its lines begins."""

    async def do(self, command: str) -> real.ExecResult:
        """Run a command. If it breaks off, it is sent again, as the message of a reply is."""
        return await repeat(lambda: self.view.exec(command, timeout_s=120))

    async def look(self) -> Tree:
        """What is in `/workspace` now."""
        files, self.folders, self.twins = unpack(await self.packed("."))
        return files

    async def packed(self, folder: str) -> bytes:
        """The folder as a tar file. A provider may lose a part of an output on the way, so this looks again then."""
        pack = f"text=$(tar -C {folder} -cf - . | base64 -w0); echo $text; echo $text | sha256sum"
        for _ in range(5):
            result = await self.do(pack)
            text, _, hash = result.stdout.partition("\n")
            if hashlib.sha256(f"{text}\n".encode()).hexdigest() == hash[:64]:
                return base64.b64decode(text)
            warnings.warn(f"of an output, {len(result.stdout)} characters arrived: {result}"[:300], stacklevel=2)
        raise AssertionError(f"no whole output of {pack!r}")

    async def check(self) -> None:
        """Compare what the view shows."""
        before = self.folders
        found = await self.look()
        for name in self.writers.keys() & found.keys() & self.model.beside.keys():
            self.model.beside[name] = check_written(self.writers[name], found[name])
        self.writers = {}
        self._leave_open(found)
        expected = self.model.shown()
        assert found == expected, f"the view differs in (found, expected): {both(found, expected)}"
        known = before | {folder for name in found for folder in model.around(name)}
        patterns = (self.model.sees, self.model.writes, *self.model.evidence)
        leaked = {f for f in self.folders - known if not any(model.covers(each, f) for each in patterns)}
        assert not leaked, f"the view gives away the names of folders that it does not show: {leaked}"

    def _leave_open(self, found: Tree) -> None:
        """The rules do not say whether the next reply finds a pipe, or a key in a file that is in no commit."""
        for name, what in list(self.model.beside.items()):
            if name in found and found[name] == model.without(KEY.encode(), {"": what})[""]:
                self.model.beside[name] = found[name]
            elif name not in found and isinstance(what, Pipe):
                del self.model.beside[name]

    async def end_reply(self) -> CommitId:
        """End the reply and compare the commit, the names, and what the next reply finds."""
        left, id, before = await self.look(), new_id(), self.commit
        top = "" if self.model.folder == "." else f"{self.model.folder}/"
        written = {name: line for name, line in self.writers.items() if model.covers(self.model.writes, name)}
        # If the answer never comes, this is what the commit has to hold, if there is one.
        self.item.trees[id] = replace(self.model).end_reply(left).commit
        self.item.uncertain[id] = {top + name: line for name, line in written.items()}
        told = await self.view.commit(id)
        for name, line in written.items():  # Only now is it certain how far the process got.
            left[name] = check_written(line, File(await self.item.history.read(told.commit, top + name)))
        showed, tidy = self.model.shown(), cleaned(left)
        expected = self.model.end_reply(left)
        del self.item.trees[id], self.item.uncertain[id]
        # The rules do not say whether a file changed that is the same again once its key is replaced.
        open = {shown_name(name) for name, what in tidy.items() if showed.get(name) == what != left.get(name)}
        compare_all_names(told, expected, open)
        assert told.commit == (id if expected.changed else before)
        self.item.trees[told.commit] = expected.commit
        await self.item.check(told.commit)
        assert await self.item.history.has([told.commit, new_id()]) == [True, False]
        self.commit = told.commit
        await self.check()
        return told.commit

    async def move(self, to: CommitId, is_quiet: bool = False) -> None:
        """As the engine does it: a look at the files is a reply too, so it is ended first. If the next reply is quiet,
        nothing runs in it, not even a look."""
        await self.view.commit(new_id())
        await self.view.move(to)
        self.model.move(self.item.trees[to])
        self.commit = to
        if not is_quiet:
            return await self.check()
        told = await self.view.commit(new_id())
        assert told.commit == to
        compare_all_names(told, self.model.end_quiet_reply())

    async def close(self) -> None:
        await self.view.close()


def as_files(files: Tree) -> list[real.File]:
    """What `History.files` has to say about them."""
    listed = []
    for name, what in sorted(files.items()):
        if isinstance(what, Link):
            target = model.as_bytes(what.to)
            listed.append(real.File(name, len(target), f"link {hashlib.sha256(target).hexdigest()}", link=what.to))
        elif isinstance(what, File):
            size, hash = len(what.content), hashlib.sha256(what.content).hexdigest()
            listed.append(real.File(name, size, hash, what.executable))
    return listed


def compare_all_names(told: real.Committed, expected: model.Reply, open: Collection[str] = ()) -> None:
    """`open` are names that a reply may or may not say that it put back or left out."""
    assert KEY not in str(told)
    for kind in ("changed", "added", "deleted"):
        compare_names(kind, getattr(told, kind), getattr(expected, kind))
    for kind in ("put_back", "left_out"):
        names: real.Names = getattr(told, kind)
        certain = [name for name in getattr(expected, kind) if shown_name(name) not in open]
        compare_names(kind, names, certain + [name for name in names.first if shown_name(name) in open])


def check_written(line: bytes, what: File | Link | Pipe) -> File | Link | Pipe:
    """Whether a process that writes such lines, each with a number, over and over into a file can have left this."""
    assert isinstance(what, File) and re.fullmatch(rb"(%s\d+\n)?" % re.escape(line), what.content), what
    return what


def compare_names(kind: str, told: real.Names, expected: Collection[str]) -> None:
    names = sorted(shown_name(name) for name in expected)
    first = sorted(shown_name(name) for name in told.first)
    assert told.count == len(names), f"{kind} counts {told.count} instead of {len(names)}: {first} instead of {names}"
    assert len(first) == min(len(names), 100), f"{kind} has {len(first)} names of {len(names)}"
    if len(names) <= 100:
        assert first == names, f"{kind} is {first} instead of {names}"
    else:
        assert set(first) <= set(names), f"{kind} has names that do not belong there: {set(first) - set(names)}"


def shown_name(name: str) -> str:
    """With one `�` for all that cannot be shown, however many of them an implementation takes, and without a key, which
    only a commit has to replace."""
    return re.sub("�+", "�", model.as_bytes(name).decode(errors="replace")).replace(KEY, "[secret]")


def both(found: Tree, expected: Tree) -> dict[str, tuple[object, object]]:
    return {name: (found.get(name), expected.get(name)) for name in sorted(model.differences(found, expected))}


def unpack(packed: bytes) -> tuple[Tree, set[str], set[str]]:
    """The files and the folders in a tar file, and which of the files are second names of others."""
    files: Tree = {}
    folders, twins = set(), set()
    with tarfile.open(fileobj=io.BytesIO(packed), errors="surrogateescape") as archive:
        for entry in archive:
            name = entry.name.removeprefix("./")
            if entry.isdir():
                folders.add(name)
            elif entry.islnk():
                files[name] = files[entry.linkname.removeprefix("./")]
                twins.add(name)
            elif entry.issym():
                files[name] = Link(entry.linkname)
            elif content := archive.extractfile(entry):
                files[name] = File(content.read(), bool(entry.mode & 0o100))
            else:
                files[name] = Pipe()
    return files, folders - {"."}, twins


def lay_out(files: Tree, folder: Path) -> None:
    """Make these files in a local folder."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, what in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(what, Link):
            path.symlink_to(what.to)
        elif isinstance(what, File):
            path.write_bytes(what.content)
            path.chmod(0o755 if what.executable else 0o644)
        else:
            os.mkfifo(path)


def look_at(path: Path) -> Tree | File | Link:
    """A local folder, file or link."""
    if path.is_symlink():
        return Link(os.readlink(path))
    if path.is_file():
        return File(path.read_bytes(), bool(path.stat().st_mode & 0o100))
    files: Tree = {}
    for top, folders, names in os.walk(path):
        for name in (*folders, *names):
            each = Path(top, name)
            if each.is_symlink() or each.is_file():
                files[each.relative_to(path).as_posix()] = look_at(each)
    return files
