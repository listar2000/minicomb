"""Plain folders on this computer: list, copy and hash them, and find a file in them, without following links.

An agent can put anything into a folder: links that lead elsewhere or nowhere, pipes, and names that are no text. So a
file or a link is taken for what it is, wherever it leads, and pipes, sockets and devices are left out.
"""

from __future__ import annotations

import atexit
import functools
import hashlib
import os
import shutil
import tempfile
import uuid
from collections.abc import Collection, Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import NamedTuple

from minicomb.errors import FileProblem

scratch: ContextVar[Path | None] = ContextVar("minicomb_scratch", default=None)
"""The folder in which `new_folder` makes folders. Whoever sets it deletes it. While it is None, there is a temporary
one, which is deleted when Python ends."""


def new_folder() -> Path:
    """An empty folder in `scratch`, for a copy that Python can work with."""
    folder = (scratch.get() or _temporary_folder()) / uuid.uuid4().hex
    folder.mkdir()
    return folder


@functools.cache
def _temporary_folder() -> Path:
    folder = Path(tempfile.mkdtemp(prefix="minicomb-"))
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    return folder


class Content(NamedTuple):
    """What a file or a link is, apart from its name."""

    size: int
    """In bytes. For a link, how long the path is that it leads to."""
    hash: str
    """The SHA-256 of its content. That of a link has a form that no file's has, so nothing takes one for the other."""
    executable: bool = False
    link: str | None = None


def content_of(path: Path) -> Content:
    if path.is_symlink():
        return link_to(os.readlink(path))
    hash, about = hashlib.sha256(), path.stat()
    for piece in pieces_of(path):  # Python 3.9 has no `file_digest`.
        hash.update(piece)
    return Content(about.st_size, hash.hexdigest(), bool(about.st_mode & 0o100))


def link_to(target: str) -> Content:
    told = os.fsencode(target)
    return Content(len(told), f"link {hashlib.sha256(told).hexdigest()}", link=target)


def pieces_of(path: str | Path) -> Iterator[bytes]:
    """The content of a file, a part at a time, so that a large one does not have to fit in memory."""
    with open(path, "rb") as file:
        while piece := file.read(1 << 20):
            yield piece


def files_and_links(folder: Path, *, without: Collection[str] = ()) -> list[str]:
    """The names of all files and links below `folder`, sorted, whatever the links lead to. `without` has
    the names of files and folders in it to leave out."""
    return sorted(name for name, entry in _walk(folder, without) if _is_file_or_link(entry))


def copy_folder(source: Path, target: Path, *, without: Collection[str] = ()) -> None:
    """Copy what is in the folder `source` to the folder `target`, which is new or empty. Files keep whether they can be
    executed, and their times. Links stay links, wherever they lead. Empty folders are copied too. `without` has
    the names of files and folders in `source` to leave out."""
    target.mkdir(exist_ok=True)
    for name, entry in _walk(source, without):
        if _is_file_or_link(entry):
            shutil.copy2(entry, target / name, follow_symlinks=False)
        elif entry.is_dir():
            (target / name).mkdir()


def find(top: Path, folder: str, name: str) -> Path:
    """Where the file or folder `name` of `top/folder` really is. Raise `FileProblem` when it is not there, or when a
    link on the way leads out of `top/folder`."""
    inside = os.path.normpath(os.path.join(os.path.realpath(top), folder))
    try:
        path = os.path.realpath(os.path.join(inside, name))
    except ValueError as error:
        raise FileProblem(f"{name!r} cannot be the name of a file") from error
    if not _is_in(path, inside):
        raise FileProblem(f"{name} leads out of the folder")
    if not os.path.isfile(path) and not os.path.isdir(path):  # Opening a pipe would wait forever.
        raise FileProblem(f"{name} is not a file" if os.path.lexists(path) else f"{name} is missing")
    return Path(path)


def remove_links_out(folder: Path) -> None:
    """Remove the links that lead out of `folder`, so that Python follows none of them."""
    top = os.path.realpath(folder)
    links = [path for name in files_and_links(folder) if (path := folder / name).is_symlink()]
    # Look at all of them first, because one may lead through another.
    for link in [link for link in links if not _is_in(os.path.realpath(link), top)]:
        link.unlink()


def _is_in(path: str, folder: str) -> bool:
    return os.path.commonpath([path, folder]) == folder


def _is_file_or_link(entry: os.DirEntry[str]) -> bool:
    return entry.is_symlink() or entry.is_file()


def _walk(folder: Path, without: Collection[str] = ()) -> list[tuple[str, os.DirEntry[str]]]:
    """Everything below `folder` but what is in `without`, by name, each folder before what is in it. No link is
    followed."""
    found = []
    waiting = [""] if folder.is_dir() else []
    while waiting:
        top = waiting.pop()
        with os.scandir(folder / top) as entries:
            for entry in entries:
                if top + entry.name in without:
                    continue
                found.append((top + entry.name, entry))
                if entry.is_dir(follow_symlinks=False):
                    waiting.append(f"{top}{entry.name}/")
    return found
