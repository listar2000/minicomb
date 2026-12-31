"""The commits of an item as files. This computer has a store with all of them, and a machine that holds the views has
one with what it needs. It is the same code, so it works with Python 3.9.

    commits/<id>.json    the parent of a commit, and the files in which it differs from it
    data/<name>          each content once, under a name that is made from its hash
    work/                what is being made, already without keys, except for the copies of files of a privileged view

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
import time
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from minicomb.engine.files.trees import CommitId, File, Tree, new_id
from minicomb.engine.secrets import Secrets
from minicomb.folders import files_and_links, link_to, pieces_of

_KEPT_TREES = 4
"""How many trees a store keeps in memory, those used last. With 100,000 files, the first needs about 45 MB, and each
other one 5, if it was made from one of these."""
_making = threading.Lock()
"""Only one tree is made at a time, in all stores together, because an unfinished one needs memory too."""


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
        if (tree := self._trees.get(id)) is None:
            with _making:
                waiting, at = [], id
                while at and (tree := self._trees.get(at)) is None:
                    at, changed = self.read(at)
                    waiting.append(changed)
                files: dict[str, File | None] = {**(tree or {})}
                for changed in reversed(waiting):
                    files.update(changed)
                tree = {name: file for name, file in files.items() if file}
        self._trees.pop(id, None)  # Another thread that misses it now makes it again.
        self._trees[id] = tree
        for unused in [*self._trees][:-_KEPT_TREES]:
            self._trees.pop(unused, None)
        return tree

    def close(self) -> None:
        """Nobody reads its trees any more."""
        self._trees.clear()

    # Contents

    def contents(self, id: CommitId) -> set[str]:
        """The hashes of the contents that came with a commit. A link has none."""
        return {file.hash for file in self.read(id)[1].values() if file and file.link is None}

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
            copy_file(path, new)
            try:
                os.link(new, kept)  # Never over one that another process kept meanwhile, because a save may have that.
            except FileExistsError:
                pass
            except OSError:
                new.replace(kept)
            new.unlink(missing_ok=True)

    def take_in(
        self, folder: Path, secrets: Secrets, names: Iterable[str] | None = None, *, is_in_use: bool = False
    ) -> dict[str, File]:
        """The files and links with these names in a folder, or all of them, as a commit has them: without the keys in
        them, and with their contents kept. Nothing changes in the folder, so this can be done again if it was cut
        off. If it `is_in_use`, something may go on writing to the files, so copies are kept."""
        names = files_and_links(folder) if names is None else names
        return {name: self._take(f"{folder}/{name}", name, secrets, is_in_use) for name in names}

    def _take(self, path: str | Path, name: str, secrets: Secrets, is_in_use: bool) -> File:
        status = os.lstat(path)
        if stat.S_ISLNK(status.st_mode):
            return File(name, *link_to(secrets.clean(os.readlink(path))), time=status.st_mtime_ns)
        new = self.folder / "work" / new_id()
        if is_in_use:
            copy_file(path, new)
            path = new
        size, hash, written = os.stat(path).st_size, hashlib.sha256(), status.st_mtime_ns
        if not secrets.are_in(hash.update(piece) or piece for piece in pieces_of(path)):
            self.keep(path, hash.hexdigest())
        else:
            content = secrets.clean_content(b"".join(pieces_of(path)))
            size, hash, written = len(content), hashlib.sha256(content), time.time_ns()
            new.write_bytes(content)
            self.keep(new, hash.hexdigest())
        new.unlink(missing_ok=True)
        return File(name, size, hash.hexdigest(), bool(status.st_mode & 0o100), time=written)

    def forget(self, commits: Iterable[CommitId]) -> None:
        """Delete the contents that belong to these commits, because they are somewhere else too."""
        there = {*os.listdir(self.folder / "data")}  # Most contents have never been here.
        for id in commits:
            for hash in self.contents(id) if there and self.has(id) else ():
                if (name := name_of(hash)) in there:
                    there.remove(name)
                    os.unlink(self.folder / "data" / name)


def name_of(hash: str) -> str:
    """The name in `data/` of the content with this hash."""
    # With a longer one, each file that shows it in a view would need 4 KB on the machine's disk.
    return base64.urlsafe_b64encode(bytes.fromhex(hash)[:16]).decode()[:22]


def copy_file(source: str | Path, to: str | Path) -> None:
    """Copy a file with its time, but never over one that is there. Long stretches of zeros take no space."""
    with open(source, "rb") as old, open(to, "xb") as new:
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
