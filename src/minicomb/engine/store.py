"""The commits of an item as files. This computer has a store with all of them, and a machine that holds the views has
one with what it needs. It is the same code, so it works with Python 3.9.

    commits/<id>.json    the parent of a commit, and the files in which it differs from it
    data/<name>          each content once, under a name that is made from its hash
    work/                what is being made

Nothing in the first two ever changes, and each appears there whole. A commit can be there without its contents.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import shutil
import stat
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from minicomb.engine.secrets import Secrets
from minicomb.engine.trees import CommitId, File, Tree, around, folders_of, new_id
from minicomb.folders import content_of, files_and_links

_MOST_LISTED = 200_000
"""Of how many files the commits used last are kept in memory, all together. The last one is kept in any case."""


class Store:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._trees: dict[CommitId, Tree] = {}

    def prepare(self) -> None:
        """Make the folders, and remove what was cut off."""
        shutil.rmtree(self.folder / "work", ignore_errors=True)
        for name in ("commits", "data", "work"):
            (self.folder / name).mkdir(parents=True, exist_ok=True)

    @contextlib.contextmanager
    def work(self) -> Iterator[Path]:
        """A new folder on the same disk, deleted at the end of the block."""
        folder = self.folder / "work" / new_id()
        folder.mkdir()
        try:
            yield folder
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    # Commits

    def commits(self) -> list[CommitId]:
        return [path.stem for path in (self.folder / "commits").iterdir()]

    def has(self, id: CommitId) -> bool:
        return (self.folder / "commits" / f"{id}.json").exists()

    def commit(self, id: CommitId) -> str:
        """As `add` takes it."""
        return (self.folder / "commits" / f"{id}.json").read_text()

    def add(self, id: CommitId, commit: str) -> None:
        """Adding it twice is fine."""
        new = self.folder / "work" / new_id()
        new.write_text(commit)
        with contextlib.suppress(FileExistsError):
            os.link(new, self.folder / "commits" / f"{id}.json")
        new.unlink()

    def make(self, id: CommitId, parent: CommitId | None, changed: Mapping[str, File | None]) -> None:
        """Make the commit `id`, which differs from `parent` in these files. None means that the file is gone."""
        self.add(id, json.dumps({"parent": parent, "changed": as_json(changed)}))

    def read(self, id: CommitId) -> tuple[CommitId | None, dict[str, File | None]]:
        """The parent of a commit, and what `make` was given."""
        commit = json.loads(self.commit(id))
        return commit["parent"], from_json(commit["changed"])

    def line(self, id: CommitId | None) -> list[CommitId]:
        """This commit and those that it came from, the oldest first."""
        line = []
        while id:
            line.append(id)
            id = self.read(id)[0]
        return line[::-1]

    def tree(self, id: CommitId | None) -> Tree:
        """All files of a commit."""
        waiting, at = [], id
        while at and at not in self._trees:
            at, changed = self.read(at)
            waiting.append(changed)
        if not waiting:
            return self._trees[at] if at else {}
        files: dict[str, File | None] = dict(self._trees[at]) if at else {}
        for changed in reversed(waiting):
            files.update(changed)
        assert id
        self._trees[id] = tree = {name: file for name, file in files.items() if file}
        while len(self._trees) > 1 and sum(map(len, [*self._trees.values()])) > _MOST_LISTED:
            self._trees.pop(next(iter(self._trees)), None)
        return tree

    # Contents

    def place(self, hash: str) -> Path:
        """Where the content with this hash is, if it is there. Only read it, whatever its mode says."""
        # With a longer name, each file that shows it in a view would need 4 KB on the machine's disk.
        return self.folder / "data" / base64.urlsafe_b64encode(bytes.fromhex(hash)[:16]).decode()[:22]

    def lacks(self, file: File) -> bool:
        """Whether its content is not there."""
        return file.link is None and not self.place(file.hash).exists()

    def keep(self, path: Path, hash: str) -> None:
        """Keep the content of the file at `path`, which has this hash. The file may be one more name of what is kept
        then, so nobody may write to it any more. If it has other names already, a copy is kept."""
        kept = self.place(hash)
        if kept.exists():
            return
        if path.stat().st_nlink > 1:
            new = self.folder / "work" / new_id()
            _copy(path, new)
            new.replace(kept)
        else:
            with contextlib.suppress(FileExistsError):  # Somebody else has just kept the same.
                os.link(path, kept)

    def take_in(self, folder: Path, secrets: Secrets, names: Iterable[str] | None = None) -> dict[str, File]:
        """The files and links with these names in a folder, or all of them, as a commit has them: without keys, and
        with their contents kept. Nothing changes in the folder, so this can be done again if it was cut off."""
        clean = {name: secrets.clean(name) for name in (files_and_links(folder) if names is None else names)}
        files = {name: self._take(folder / name, name, secrets) for name in clean if clean[name] == name}
        for name in clean.keys() - files.keys():  # A name that had a key gives way to what is there.
            new = clean[name]
            if new not in files and new not in folders_of(files) and not any(way in files for way in around(new)):
                files[new] = self._take(folder / name, new, secrets)
        return files

    def _take(self, path: Path, name: str, secrets: Secrets) -> File:
        status = path.lstat()
        if stat.S_ISLNK(status.st_mode):
            to = secrets.clean(os.readlink(path))
            hash = hashlib.sha256(os.fsencode(to)).hexdigest()
            return File(name, len(os.fsencode(to)), hash, link=to, time=status.st_mtime_ns)
        new = self.folder / "work" / new_id()
        source = new if secrets.clean_copy(path, new) else path
        about = content_of(source)
        self.keep(source, about.hash)
        if source is new:
            new.unlink()
        return File(name, about.size, about.hash, bool(status.st_mode & 0o100), time=status.st_mtime_ns)

    def forget(self, commits: Iterable[CommitId]) -> None:
        """Delete the contents that belong to these commits, because they are somewhere else too."""
        for id in commits:
            for file in self.read(id)[1].values() if self.has(id) else ():
                if file and file.link is None:
                    with contextlib.suppress(FileNotFoundError):
                        self.place(file.hash).unlink()


def _copy(source: Path, to: Path) -> None:
    """Copy a file with its time. Long stretches of zeros take no space in the copy."""
    with source.open("rb") as old, to.open("xb") as new:
        while piece := old.read(1 << 20):
            if piece.count(0) == len(piece):
                new.seek(len(piece), os.SEEK_CUR)
            else:
                new.write(piece)
        new.truncate()
    shutil.copystat(source, to)


def as_json(files: Mapping[str, File | None]) -> dict[str, object]:
    return {
        name: file and [file.size, file.hash, file.executable, file.link, file.time] for name, file in files.items()
    }


def from_json(files: Mapping[str, Any]) -> dict[str, File | None]:
    return {name: File(name, *about) if about else None for name, about in files.items()}
