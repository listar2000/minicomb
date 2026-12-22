"""The workspace: the folder a step works on."""

from __future__ import annotations

import atexit
import errno
import functools
import hashlib
import json
import os
import re
import shutil
import tempfile
import uuid
from collections.abc import Sequence, Set
from contextlib import suppress
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from minicomb.errors import FileProblem

copies: ContextVar[Path | None] = ContextVar("minicomb_copies", default=None)
"""The folder that holds what `new_folder` makes. Whoever sets it deletes that folder. While it is None, there is a
temporary one, which is deleted when Python ends."""


def new_folder() -> Path:
    """An empty folder in `copies`, for a fork or a download."""
    folder = (copies.get() or _temporary_folder()) / uuid.uuid4().hex
    folder.mkdir()
    return folder


@functools.cache
def _temporary_folder() -> Path:
    folder = Path(tempfile.mkdtemp(prefix="minicomb-"))
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    return folder


def patterns_of(patterns: str | Sequence[str]) -> tuple[str, ...]:
    """The patterns in an argument that may be one or several, such as `makes`."""
    return (patterns,) if isinstance(patterns, str) else tuple(patterns)


def files_and_links(folder: Path) -> list[str]:
    """The names of all files and links below `folder`, whatever the links point to. No link is followed."""
    return [name for name, entry in _walk(folder) if entry.is_symlink() or entry.is_file()]


def copy_folder(source: Path, target: Path) -> None:
    """Copy what is in the folder `source` to the folder `target`, which is new or empty.

    Files keep their executable bit and their times. Links stay links, wherever they lead. Empty folders are copied
    too. Pipes, sockets and devices are left out.
    """
    target.mkdir(exist_ok=True)
    for name, entry in _walk(source):
        if entry.is_symlink() or entry.is_file():
            shutil.copy2(entry, target / name, follow_symlinks=False)
        elif entry.is_dir():
            (target / name).mkdir()


class Workspace:
    """A folder of files. Every name is relative to it, with `/` between parts.

    A pattern is a file name, a folder name ending in `/` for everything below it, or a glob in which `*` stays
    within one part of the path and `**` crosses parts. Every other character stands for itself. A name that leaves
    the workspace, directly or through a link, raises `FileProblem`. A pattern matches nothing outside, and removing
    or replacing a link leaves what it points to as it was.

    A link to a file in the workspace counts as that file, and no other link does. When `images` is a link to another
    folder, `images/one.png` is a file, but `images/` and `images/*` match nothing. A copy of a folder keeps links as
    links, and leaves out pipes and the like.
    """

    def __init__(self, path: Path) -> None:
        self._path = Path(os.path.realpath(path))

    @property
    def path(self) -> Path:
        """The folder on this machine, for code that needs a real path.

        Raise `FileProblem` when a link has taken its place since this object was made, as an agent may do to a
        folder that `at` gave.
        """
        if os.path.realpath(self._path) != str(self._path):
            raise FileProblem(f"{self._path.name} was replaced by a link")
        return self._path

    def read(self, name: str) -> str:
        """The file as UTF-8 text. Raise `FileProblem` when it is missing or is not UTF-8."""
        try:
            return self.read_bytes(name).decode()
        except UnicodeDecodeError as error:
            raise FileProblem(f"{name} is not UTF-8 text: {error.reason} at byte {error.start}") from error

    def read_bytes(self, name: str) -> bytes:
        path = self._locate(name)
        if not os.path.isfile(path):  # Opening a pipe would wait forever.
            raise FileProblem(f"{name} is not a file" if os.path.exists(path) else f"{name} is missing")
        return path.read_bytes()

    def json(self, name: str) -> Any:
        """The file as JSON. Raise `FileProblem` when it is missing or does not parse."""
        try:
            return json.loads(self.read(name))
        except (ValueError, RecursionError) as error:
            raise FileProblem(f"{name} is not valid JSON: {error}") from error

    def write(self, name: str, content: str | bytes) -> None:
        """Write a file, making its folders."""
        path = self._make_room(self._locate(name))
        path.write_bytes(content.encode() if isinstance(content, str) else content)

    def write_json(self, name: str, value: Any) -> None:
        self.write(name, json.dumps(value, indent=2, ensure_ascii=False) + "\n")

    def exists(self, pattern: str) -> bool:
        """Whether any file matches. A folder with no files in it does not count."""
        return bool(self.files(pattern))

    def files(self, *patterns: str) -> list[str]:
        """The names of the files that match any pattern, or of all files, sorted."""
        return list(self._contents(patterns))

    def hashes(self, *patterns: str) -> dict[str, str]:
        """The SHA-256 of each file `files` lists."""
        hashes = {}
        for name, path in self._contents(patterns).items():
            with path.open("rb") as file:
                hashes[name] = hashlib.file_digest(file, "sha256").hexdigest()
        return hashes

    def copy(self, source: str | Path, to: str) -> None:
        """Copy a file or folder to `to`, replacing what is there.

        A `str` source is a name in this workspace. A `Path` source is on this machine.
        """
        origin = self._locate(source) if isinstance(source, str) else source.resolve(strict=True)
        copy = new_folder() / "copy"
        if os.path.isdir(origin):
            copy_folder(origin, copy)
        elif os.path.isfile(origin):
            shutil.copy2(origin, copy)
        else:
            raise FileProblem(f"{source} is missing")
        self._replace(to, copy)
        copy.parent.rmdir()

    def remove(self, pattern: str) -> None:
        """Remove the files that match and the folders this empties. Removing nothing is fine."""
        self._remove(set(self._matching([pattern]).values()))

    def at(self, folder: str) -> Workspace:
        """The workspace that starts at `folder`. It shares its files with this one."""
        return Workspace(self._locate(folder))

    def fork(self) -> Workspace:
        """A separate copy. Changes to either do not reach the other."""
        folder = new_folder()
        copy_folder(self.path, folder)
        return Workspace(folder)

    def adopt(self, other: Workspace, *patterns: str) -> None:
        """Make this workspace equal `other`, or only the files that match `patterns`, in both directions:
        a matching file that `other` lacks is removed here.

        With `patterns`, a link that counts as a file arrives as a file with that content, because what it leads to
        may not match. A link here gives way where `other` has a folder. Other links are left alone.

        With `patterns`, a file in the way or two files that links make one raise `FileProblem`, and some files may
        have changed by then. To be able to go back, adopt into a fork.
        """
        if not patterns:
            self._replace(".", other.fork().path)
            return
        if self.path.is_relative_to(other.path) or other.path.is_relative_to(self.path):
            other = other.fork()  # Otherwise a file could be removed here before it is copied.
        theirs = other._contents(patterns)
        self._remove({self._locate(name, follow=False) for name in self.files(*patterns) if name not in theirs})
        for folder in sorted({str(folder) for name in theirs for folder in Path(name).parents}):
            path = self._locate(folder, follow=False)
            if path.is_symlink() and not (other.path / folder).is_symlink():
                path.unlink()
        sources: dict[Path, Path] = {}
        for name, source in theirs.items():
            path = self._locate(name, follow=False)
            if sources.setdefault(path, source) != source:
                raise FileProblem(f"{name} cannot be written, because a link makes it the same file as another one")
            if _is_file_or_link(path):
                path.unlink()
            shutil.copy2(source, self._make_room(path))

    def _locate(self, name: str, *, follow: bool = True) -> Path:
        """Where `name` really is. With `follow` False, a link at its end stands for itself."""
        path = os.path.normpath(self._path / name)
        folder, last = os.path.split(path)
        try:
            real = os.path.realpath(path) if follow else os.path.join(os.path.realpath(folder), last)
        except ValueError as error:
            raise FileProblem(f"{name!r} cannot be a file name") from error
        if os.path.commonpath([real, self._path]) != str(self._path):
            raise FileProblem(f"{name} leads out of the workspace")
        return Path(real)

    def _make_room(self, path: Path) -> Path:
        """Make the folders for a file at `path`, and return `path`."""
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            if error.errno not in (errno.EEXIST, errno.ENOTDIR, errno.ELOOP):
                raise
            name = path.relative_to(self._path)
            raise FileProblem(f"{name} cannot be written, because a part of its path is not a folder") from error
        if os.path.lexists(path) and not os.path.isfile(path):
            raise FileProblem(f"{path.relative_to(self._path)} cannot be written, because it is not a file")
        return path

    def _replace(self, name: str, source: Path) -> None:
        """Move `source` to `name` and delete what was there."""
        path = self._locate(name, follow=False)
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif os.path.lexists(path):
            path.unlink()
        shutil.move(source, self._make_room(path))

    def _remove(self, paths: Set[Path]) -> None:
        """Remove files and links, and the folders this empties."""
        for path in paths:
            path.unlink()
        for folder in {path.parent for path in paths}:
            while folder != self._path:
                try:
                    folder.rmdir()
                except OSError:  # It is not empty, or gone already.
                    break
                folder = folder.parent

    def _matching(self, patterns: Sequence[str]) -> dict[str, Path]:
        """The files and links that match, by name, and where they really are."""
        found: dict[str, Path] = {}
        for pattern in patterns:
            name = os.path.normpath(pattern) + ("/**" if pattern.endswith("/") else "")
            if "*" in name:
                folder = self.path
                matches = _glob(name.removeprefix("./")).fullmatch
                found.update({name: folder / name for name in files_and_links(folder) if matches(name)})
                continue
            with suppress(FileProblem):
                path = self._locate(name, follow=False)
                if _is_file_or_link(path):
                    found[name] = path
        return found

    def _contents(self, patterns: Sequence[str]) -> dict[str, Path]:
        """What `files` lists, and where the content of each file is, which is somewhere else for a link."""
        contents = {}
        for name, path in sorted(self._matching(patterns or ["**"]).items()):
            with suppress(FileProblem):
                content = self._locate(name) if path.is_symlink() else path
                if os.path.isfile(content):
                    contents[name] = content
        return contents


def _glob(pattern: str) -> re.Pattern[str]:
    meanings = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*"}
    parts = re.split(r"((?<![^/])\*\*/|\*\*|\*)", pattern)
    return re.compile("".join(meanings.get(part) or re.escape(part) for part in parts), re.DOTALL)


def _is_file_or_link(path: Path) -> bool:
    return os.path.islink(path) or os.path.isfile(path)


def _walk(folder: Path) -> list[tuple[str, os.DirEntry[str]]]:
    """Everything below `folder` by name, each folder before what is in it. No link is followed."""
    found = []
    waiting = [""] if folder.is_dir() else []
    while waiting:
        top = waiting.pop()
        with os.scandir(folder / top) as entries:
            for entry in entries:
                found.append((top + entry.name, entry))
                if entry.is_dir(follow_symlinks=False):
                    waiting.append(f"{top}{entry.name}/")
    return found
