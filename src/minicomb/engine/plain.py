"""Commits as plain folders on this computer. `copies` keeps all of an item's commits this way, and `layers` those that
no machine has yet."""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from itertools import count
from pathlib import Path

from minicomb.engine import trees
from minicomb.engine.history import (
    Bring,
    Change,
    CommitId,
    Committed,
    Copy,
    File,
    Remove,
    Write,
    new_id,
)
from minicomb.engine.secrets import Secrets
from minicomb.engine.trees import Tree
from minicomb.engine.waiting import in_thread
from minicomb.errors import FileProblem
from minicomb.folders import content_of, copy_folder, files_and_links
from minicomb.patterns import Patterns

type Source = tuple[Path, Tree]
"""A folder of this computer, and the files in it that a commit or a copy may link to."""


class PlainCommits:
    """Commits as plain folders. The files of a commit are in `<folder>/<id>/files`, and `about.json` beside it lists
    them. A name in `folder` that starts with a dot is unfinished work or waste.

    A file that did not change is a hard link to the one in the commit before. Nobody opens a file of a commit to write
    it, so no commit changes with a later one.
    """

    def __init__(self, folder: Path, secrets: Secrets) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        for unfinished in folder.glob(".*"):  # A run was killed at its work.
            shutil.rmtree(unfinished)
        self._folder = folder
        self._secrets = secrets
        self._numbers = count(1 + max(map(self._number, self._finished()), default=0))

    # As `History` says

    async def begin(self, files: Path | None, id: CommitId) -> CommitId:
        return await in_thread(self._begin, files, id)

    async def has(self, commits: Sequence[CommitId]) -> Sequence[bool]:
        return await in_thread(lambda: [self._has(id) for id in commits])

    async def files(self, at: CommitId, patterns: Patterns = None) -> Sequence[File]:
        return await in_thread(lambda: trees.covered(self.tree(at), patterns))

    async def digest(self, at: CommitId, patterns: Patterns = None) -> str:
        return await in_thread(lambda: trees.digest_of(trees.covered(self.tree(at), patterns)))

    async def read(self, at: CommitId, name: str) -> bytes:
        return await in_thread(lambda: (self.path(at) / trees.file_at(self.tree(at), name).name).read_bytes())

    async def fetch(self, at: CommitId, patterns: Patterns, to: Path, folder: str = ".") -> None:
        await in_thread(self._fetch, at, patterns, to, folder)

    async def change(self, at: CommitId, changes: Sequence[Change], id: CommitId) -> None:
        await in_thread(self._change, at, changes, id)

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
        return await in_thread(self._land, onto, base, end, id, only, folder)

    # For a history that keeps its commits here

    def commits(self) -> list[CommitId]:
        """All commits that are here, in the order in which they were made."""
        return sorted(self._finished(), key=self._number)

    def path(self, id: CommitId) -> Path:
        """The folder with the files of a commit. Only read in it."""
        return self._folder / id / "files"

    def tree(self, id: CommitId) -> dict[str, File]:
        return _tree(self._folder / id)

    def source(self, id: CommitId) -> Source:
        return self.path(id), self.tree(id)

    def forget(self, commits: Sequence[CommitId]) -> None:
        """Delete commits, because they are somewhere else by now."""
        for id in filter(self._has, commits):
            waste = self._folder / f".{new_id()}"
            (self._folder / id).rename(waste)
            shutil.rmtree(waste)

    def make(self, id: CommitId, tree: Tree, sources: Sequence[Source]) -> None:
        """Make a commit with these files, whose contents are in `sources`, without keys. Making it twice is fine."""
        if self._has(id):
            return
        with self.work() as work:
            lay_out(tree, sources, work / "files")
            files = [[file.name, file.size, file.hash, file.executable, file.link] for file in tree.values()]
            (work / "about.json").write_text(f"{next(self._numbers)}\n{json.dumps(files)}")
            try:
                work.rename(self._folder / id)
            except OSError:
                if not self._has(id):  # Otherwise the same was asked for twice at once.
                    raise

    def folder(self) -> Path:
        """A new folder on the same disk, for unfinished work. Whoever asks for it deletes it."""
        folder = self._folder / f".{new_id()}"
        folder.mkdir()
        return folder

    @contextmanager
    def work(self) -> Iterator[Path]:
        """As `folder`, deleted at the end of the block with what is still in it."""
        folder = self.folder()
        try:
            yield folder
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def take_in(self, folder: Path) -> Source:
        """Make a folder that belongs to nobody else ready to be linked to: keys are replaced, and of the modes only
        that is left which a commit keeps."""
        for name in files_and_links(folder):
            path = folder / name
            if not path.is_symlink():
                path.chmod(0o755 if path.stat().st_mode & 0o100 else 0o644)
        self._secrets.clean_files(folder)
        return folder, {name: File(name, *content_of(folder / name)) for name in files_and_links(folder)}

    # How it is done

    def _finished(self) -> list[CommitId]:
        return [path.name for path in self._folder.iterdir() if path.is_dir() and not path.name.startswith(".")]

    def _has(self, id: CommitId) -> bool:
        return (self._folder / id).is_dir()

    def _number(self, id: CommitId) -> int:
        with (self._folder / id / "about.json").open() as about:
            return int(about.readline())

    def _begin(self, files: Path | None, id: CommitId) -> CommitId:
        first = self._folder / "first"
        with self.work() as work:
            new = work / "new"
            new.mkdir()
            if files:
                copy_folder(files, new)
            source = self.take_in(new)
            if first.exists() and self._has(before := first.read_text()) and self.tree(before) == source[1]:
                return before
            self.make(id, source[1], [source])
            (work / "first").write_text(id)
            (work / "first").replace(first)
        return id

    def _fetch(self, at: CommitId, patterns: Patterns, to: Path, folder: str) -> None:
        fetch(self._folder / at, patterns, to, folder)

    def _change(self, at: CommitId, changes: Sequence[Change], id: CommitId) -> None:
        tree = self.tree(at)
        commits = {at, *(change.of for change in changes if isinstance(change, Copy) and change.of)}
        with self.work() as work:
            new = self.apply(changes, tree, self.tree, work)
            self.make(id, tree, [*map(self.source, commits), *new])

    def apply(
        self, changes: Sequence[Change], tree: dict[str, File], tree_of: Callable[[CommitId], Tree], work: Path
    ) -> list[Source]:
        """Make `changes` in `tree`. What they bring that is in no commit goes into the empty folder `work`, without
        keys, and that is what comes back."""
        sources = []
        for number, change in enumerate(changes):
            new = work / str(number)
            match change:
                case Write(name, content):
                    new.mkdir()
                    (new / "file").write_bytes(content)
                    sources.append(self.take_in(new))
                    trees.write(tree, self._secrets.clean(name), sources[-1][1]["file"])
                case Copy(name, to, of):
                    trees.put(tree, self._secrets.clean(to), trees.pick(tree_of(of) if of else tree, name))
                case Bring(path, to):
                    source, what = self._bring(path, new)
                    sources.append(source)
                    trees.put(tree, self._secrets.clean(to), what)
                case Remove(patterns):
                    trees.remove(tree, patterns)
        return sources

    def _bring(self, path: Path, new: Path) -> tuple[Source, File | Tree]:
        if path.is_dir() and not path.is_symlink():
            copy_folder(path, new)
            source = self.take_in(new)
            return source, source[1]
        if not path.is_symlink() and not path.is_file():
            raise FileProblem(f"{path} is not a file or a folder" if path.exists() else f"{path} is missing")
        new.mkdir()
        shutil.copy2(path, new / "file", follow_symlinks=False)
        source = self.take_in(new)
        return source, source[1]["file"]

    def _land(
        self, onto: CommitId, base: CommitId, end: CommitId, id: CommitId, only: Patterns, folder: str
    ) -> Committed:
        outer, inner = self.source(onto), self.source(end)
        landing = trees.land(outer[1], self.tree(base), inner[1], only, folder)
        if not landing.kinds["changed"]:
            return trees.committed(onto, landing.kinds)
        if onto == base and landing.tree == inner[1]:
            return trees.committed(end, landing.kinds)
        self.make(id, landing.tree, [outer, inner])
        return trees.committed(id, landing.kinds)


def fetch(commit: Path, patterns: Patterns, to: Path, folder: str = ".") -> None:
    """What `History.fetch` says, for a commit that lies in the folder `commit`. It changes nothing there, so it may
    also read what a run is using."""
    for file in trees.fetched(_tree(commit), patterns, folder):
        (to / file.name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(commit / "files" / folder / file.name, to / file.name, follow_symlinks=False)


def _tree(commit: Path) -> dict[str, File]:
    about = (commit / "about.json").read_text()
    return {file[0]: File(*file) for file in json.loads(about.partition("\n")[2])}


def lay_out(tree: Tree, sources: Sequence[Source], target: Path) -> None:
    """Make the new folder `target` with these files, as hard links to those with the same content in `sources`."""
    known = {
        (file.hash, file.executable): top / name
        for top, files in sources
        for name, file in files.items()
        if file.link is None  # A link to `a` has the same hash as a file with the text `a`.
    }
    target.mkdir()
    for folder in sorted(trees.folders_of(tree)):
        (target / folder).mkdir()
    for name, file in tree.items():
        if file.link is not None:
            (target / name).symlink_to(file.link)
        elif found := known.get((file.hash, file.executable)):
            _link(found, target / name)
        else:  # The same content is there, but a link to it would have its mode.
            shutil.copyfile(known[file.hash, not file.executable], target / name)
            (target / name).chmod(0o755 if file.executable else 0o644)


def _link(source: Path, target: Path) -> None:
    try:
        os.link(source, target)
    except OSError:  # Some disks have no hard links, and the others have a limit for each file.
        shutil.copy2(source, target)
