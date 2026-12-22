"""The workspace: the folder a step works on."""

from __future__ import annotations

import atexit
import functools
import hashlib
import json
import os
import re
import shutil
import tempfile
import uuid
from collections.abc import Sequence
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


class Workspace:
    """A folder of files. Every name is relative to it, with `/` between parts.

    A pattern is a file name, a folder name ending in `/` for everything below it, or a glob in which `*` stays
    within one part of the path and `**` crosses parts. Every other character stands for itself. A name that leaves
    the workspace, directly or through a link, raises `FileProblem`. A pattern matches nothing outside, and removing
    or replacing a link leaves what it points to as it was.

    A link to a file in the workspace counts as that file, and no other link does. When `images` is a link to another
    folder, `images/one.png` is a file, but `images/` and `images/*` match nothing. Copies keep links as links, and
    leave out pipes and the like.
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
        self._place(name).write_bytes(content.encode() if isinstance(content, str) else content)

    def write_json(self, name: str, value: Any) -> None:
        self.write(name, json.dumps(value, indent=2, ensure_ascii=False) + "\n")

    def exists(self, pattern: str) -> bool:
        """Whether any file matches. A folder with no files in it does not count."""
        return bool(self.files(pattern))

    def files(self, *patterns: str) -> list[str]:
        """The names of the files that match any pattern, or of all files, sorted."""
        return sorted(filter(self._is_file, self._matching(patterns or ("**",))))

    def hashes(self, *patterns: str) -> dict[str, str]:
        """The SHA-256 of each file `files` lists."""
        hashes = {}
        for name in self.files(*patterns):
            with self._locate(name).open("rb") as file:
                hashes[name] = hashlib.file_digest(file, "sha256").hexdigest()
        return hashes

    def copy(self, source: str | Path, to: str) -> None:
        """Copy a file or folder to `to`, replacing what is there.

        A `str` source is a name in this workspace. A `Path` source is on this machine.
        """
        origin = self._locate(source) if isinstance(source, str) else source.resolve(strict=True)
        copy = new_folder() / "copy"
        if os.path.isdir(origin):
            _copy_folder(origin, copy)
        elif os.path.isfile(origin):
            shutil.copy2(origin, copy)
        else:
            raise FileProblem(f"{source} is missing")
        self._replace(to, copy)
        copy.parent.rmdir()

    def remove(self, pattern: str) -> None:
        """Remove the files that match and the folders this empties. Removing nothing is fine."""
        for name in self._matching([pattern]):
            self._remove(name)

    def at(self, folder: str) -> Workspace:
        """The workspace that starts at `folder`. It shares its files with this one."""
        return Workspace(self._locate(folder))

    def fork(self) -> Workspace:
        """A separate copy. Changes to either do not reach the other."""
        folder = new_folder()
        _copy_folder(self.path, folder)
        return Workspace(folder)

    def adopt(self, other: Workspace, *patterns: str) -> None:
        """Make this workspace equal `other`, or only the files that match `patterns`, in both directions:
        a matching file that `other` lacks is removed here."""
        if not patterns:
            self._replace(".", other.fork().path)
            return
        names = self._matching(patterns) | other._matching(patterns)
        theirs = sorted(filter(other._has, names))
        # One of the two may be a folder of the other, so copy everything before removing anything.
        copy = Workspace(new_folder())
        for name in theirs:
            shutil.copy2(other._locate(name, follow=False), copy._place(name, follow=False), follow_symlinks=False)
        for name in filter(self._has, names):
            self._remove(name)
        for name in theirs:
            shutil.move(copy._locate(name, follow=False), self._place(name, follow=False))
        shutil.rmtree(copy.path)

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

    def _place(self, name: str, *, follow: bool = True) -> Path:
        """Where to write the file `name`, with its folders made."""
        path = self._locate(name, follow=follow)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except (FileExistsError, NotADirectoryError) as error:
            raise FileProblem(f"{name} cannot be written, because a part of its path is not a folder") from error
        if os.path.exists(path) and not os.path.isfile(path):
            raise FileProblem(f"{name} cannot be written, because it is not a file")
        return path

    def _replace(self, name: str, source: Path) -> None:
        """Move `source` to `name` and delete what was there."""
        path = self._locate(name, follow=False)
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif os.path.lexists(path):
            path.unlink()
        shutil.move(source, self._place(name, follow=False))

    def _remove(self, name: str) -> None:
        path = self._locate(name, follow=False)
        path.unlink()
        for folder in path.parents:
            if folder == self._path or os.listdir(folder):
                break
            folder.rmdir()

    def _has(self, name: str) -> bool:
        """Whether there is a file or a link with this name."""
        try:
            path = self._locate(name, follow=False)
        except FileProblem:
            return False
        return os.path.islink(path) or os.path.isfile(path)

    def _is_file(self, name: str) -> bool:
        try:
            return os.path.isfile(self._locate(name))
        except FileProblem:
            return False

    def _matching(self, patterns: Sequence[str]) -> set[str]:
        """The names of the files and links that match."""
        found: set[str] = set()
        for pattern in patterns:
            name = os.path.normpath(pattern) + ("/**" if pattern.endswith("/") else "")
            if "*" in name:
                found.update(filter(_glob(name.removeprefix("./")).fullmatch, files_and_links(self.path)))
            elif self._has(name):
                found.add(name)
        return found


def _glob(pattern: str) -> re.Pattern[str]:
    meanings = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*"}
    parts = re.split(r"((?<![^/])\*\*/|\*\*|\*)", pattern)
    return re.compile("".join(meanings.get(part) or re.escape(part) for part in parts), re.DOTALL)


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


def _copy_folder(source: Path, target: Path) -> None:
    target.mkdir(exist_ok=True)
    for name, entry in _walk(source):
        if entry.is_symlink() or entry.is_file():
            shutil.copy2(entry, target / name, follow_symlinks=False)
        elif entry.is_dir():
            (target / name).mkdir()
