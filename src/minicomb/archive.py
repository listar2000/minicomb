"""Folders as tar files, which is how sandbox providers move them."""

from __future__ import annotations

import os
import shutil
import tarfile
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from minicomb.errors import MinicombError


def pack(folder: Path, archive: BinaryIO) -> None:
    """Write everything in `folder` to `archive`, a tar file, as if it belonged to root."""
    # Not every `tar` can read the names of Python's own default format.
    with tarfile.open(fileobj=archive, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for path in folder.iterdir():
            add(tar, path, path.name)


def add(tar: tarfile.TarFile, source: Path, name: str) -> None:
    """Add a file or folder to an archive under this name, as if it belonged to root. If a file has several names, each
    becomes a file of its own, because whoever changes one does not mean the others."""

    def plain(member: tarfile.TarInfo) -> tarfile.TarInfo:
        member.uid = member.gid = 0
        member.uname = member.gname = ""
        if member.islnk():
            member.type, member.linkname = tarfile.REGTYPE, ""
            member.size = (source / PurePosixPath(member.name).relative_to(name)).lstat().st_size
        return member

    tar.add(source, name, filter=plain)


def unpack(archive: BinaryIO, target: Path) -> None:
    """Make `target` equal the folder in `archive`.

    An agent may have made the archive so that it writes elsewhere. So no name may leave `target`, and the links, which
    may point anywhere, are made last. By then every folder and file is in place, so nothing is made through a link. A
    link in the place of `target` is replaced, too.

    The folders in it keep their modes, except that the owner can always read and change them. If not, only root could
    copy or remove a workspace in which an agent made a folder read-only.
    """
    if target.is_symlink():
        target.unlink()
    target.mkdir(parents=True, exist_ok=True)
    for path in target.iterdir():
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()

    archive.seek(0)
    links: dict[Path, str] = {}
    with tarfile.open(fileobj=archive, mode="r:") as tar:
        members = {PurePosixPath(member.name): member for member in tar}
        for name, member in members.items():
            content = members.get(PurePosixPath(member.linkname)) if member.islnk() else member
            if name.is_absolute() or ".." in name.parts or not content:
                raise MinicombError(f"The sandbox sent a file that lies outside the folder: {name}")
            path = target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if content.isdir():
                path.mkdir(exist_ok=True)
                if path != target:
                    path.chmod(member.mode & 0o777 | 0o700)
            elif content.issym():
                links[path] = content.linkname
            elif content.isfile() and (opened := tar.extractfile(content)):
                with path.open("xb") as file:
                    shutil.copyfileobj(opened, file)
                path.chmod(member.mode & 0o777)
                os.utime(path, (member.mtime, member.mtime))
    for path, destination in links.items():
        path.symlink_to(destination)
