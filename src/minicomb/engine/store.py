"""The commits of an item as files. This computer has a store with all of them, and a machine that holds the views has
one with what it needs. It is the same code, so it works with Python 3.9.

    commits/<id>.json    the parent of a commit, and the files in which it differs from it
    data/<name>          each content once, under a name that is made from its hash
    work/                what is being made, already without keys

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
import threading
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from minicomb.engine.secrets import Secrets
from minicomb.engine.trees import CommitId, File, Tree, around, folders_of, new_id
from minicomb.folders import files_and_links, pieces_of

_MOST_LISTED = 1_000_000
"""Of how many files the trees used last stay in memory, for all stores together. That is up to 700 MB."""
_trees: dict[tuple[Path, CommitId], Tree] = {}
_trees_lock = threading.Lock()
_making = threading.Lock()
"""Only one tree is made at a time, because an unfinished one needs memory too."""


class Store:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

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

    def has(self, id: CommitId) -> bool:
        return (self.folder / "commits" / f"{id}.json").exists()

    def commit(self, id: CommitId) -> str:
        """As `add` takes it."""
        return (self.folder / "commits" / f"{id}.json").read_text()

    def add(self, id: CommitId, commit: str) -> None:
        """Adding it twice is fine."""
        if not self.has(id):
            new = self.folder / "work" / new_id()
            new.write_text(commit)
            new.replace(self.folder / "commits" / f"{id}.json")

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
        if not id:
            return {}
        if (tree := _trees.get((self.folder, id))) is None:
            with _making:
                tree = self._make_tree(id)
        with _trees_lock:
            _trees.pop((self.folder, id), None)
            _trees[self.folder, id] = tree  # The last one is the one used last.
            while len(_trees) > 1 and sum(map(len, _trees.values())) > _MOST_LISTED:
                del _trees[next(iter(_trees))]
        return tree

    def _make_tree(self, id: CommitId) -> Tree:
        waiting, at, tree = [], id, None
        while at and (tree := _trees.get((self.folder, at))) is None:
            at, changed = self.read(at)
            waiting.append(changed)
        files: dict[str, File | None] = {**(tree or {})}
        for changed in reversed(waiting):
            files.update(changed)
        return {name: file for name, file in files.items() if file}

    def close(self) -> None:
        """Nobody reads its trees any more."""
        with _trees_lock:
            for key in [key for key in _trees if key[0] == self.folder]:
                del _trees[key]

    # Contents

    def place(self, hash: str) -> Path:
        """Where the content with this hash is, if it is there. Only read it, whatever its mode says."""
        return self.folder / "data" / name_of(hash)

    def lacks(self, file: File) -> bool:
        """Whether its content is not there."""
        return file.link is None and not self.place(file.hash).exists()

    def keep(self, path: str | Path, hash: str) -> None:
        """Keep the content of the file at `path`, which has this hash. The file may be one more name of what is kept
        then, so nobody may write to it any more. If it has other names already, a copy is kept."""
        kept = f"{self.folder}/data/{name_of(hash)}"
        if os.stat(path).st_nlink == 1:
            try:
                return os.link(path, kept)
            except FileExistsError:
                return
            except OSError:  # It is on another disk, or on one without hard links.
                pass
        if not os.path.exists(kept):
            new = self.folder / "work" / new_id()
            _copy(path, new)
            new.replace(kept)

    def take_in(self, folder: Path, secrets: Secrets, names: Iterable[str] | None = None) -> dict[str, File]:
        """The files and links with these names in a folder, or all of them, as a commit has them: without keys, and
        with their contents kept. Nothing changes in the folder, so this can be done again if it was cut off."""
        clean = {name: secrets.clean(name) for name in (files_and_links(folder) if names is None else names)}
        files = {name: self._take(f"{folder}/{name}", name, secrets) for name in clean if clean[name] == name}
        for name in clean.keys() - files.keys():  # A name that had a key gives way to what is there.
            new = clean[name]
            if new not in files and new not in folders_of(files) and not any(way in files for way in around(new)):
                files[new] = self._take(f"{folder}/{name}", new, secrets)
        return files

    def _take(self, path: str, name: str, secrets: Secrets) -> File:
        status = os.lstat(path)
        if stat.S_ISLNK(status.st_mode):
            to = secrets.clean(os.readlink(path))
            hash = hashlib.sha256(os.fsencode(to)).hexdigest()
            return File(name, len(os.fsencode(to)), hash, link=to, time=status.st_mtime_ns)
        size, hash = status.st_size, hashlib.sha256()
        if not secrets.are_in(hash.update(piece) or piece for piece in pieces_of(path)):
            self.keep(path, hash.hexdigest())
        else:
            content = secrets.clean_content(b"".join(pieces_of(path)))
            size, hash = len(content), hashlib.sha256(content)
            new = self.folder / "work" / new_id()
            new.write_bytes(content)
            self.keep(new, hash.hexdigest())
            new.unlink()
        return File(name, size, hash.hexdigest(), bool(status.st_mode & 0o100), time=status.st_mtime_ns)

    def forget(self, commits: Iterable[CommitId]) -> None:
        """Delete the contents that belong to these commits, because they are somewhere else too."""
        there = {*os.listdir(self.folder / "data")}  # Most contents have never been here.
        for id in commits:
            for file in self.read(id)[1].values() if there and self.has(id) else ():
                if file and file.link is None and (name := name_of(file.hash)) in there:
                    there.remove(name)
                    os.unlink(self.folder / "data" / name)


def name_of(hash: str) -> str:
    """The name in `data/` of the content with this hash."""
    # With a longer one, each file that shows it in a view would need 4 KB on the machine's disk.
    return base64.urlsafe_b64encode(bytes.fromhex(hash)[:16]).decode()[:22]


def _copy(source: str | Path, to: Path) -> None:
    """Copy a file with its time. Long stretches of zeros take no space in the copy."""
    with open(source, "rb") as old, to.open("xb") as new:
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
