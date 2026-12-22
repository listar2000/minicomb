"""The workspace: the folder a step works on."""

from __future__ import annotations

from collections.abc import Sequence
from contextvars import ContextVar
from pathlib import Path
from typing import Any

copies: ContextVar[Path | None] = ContextVar("minicomb_copies", default=None)
"""The folder that holds what `new_folder` makes. Whoever sets it deletes that folder. While it is None, there is a
temporary one, which is deleted when Python ends."""


def new_folder() -> Path:
    """An empty folder in `copies`, for a fork or a download."""
    raise NotImplementedError


def patterns_of(patterns: str | Sequence[str]) -> tuple[str, ...]:
    """The patterns in an argument that may be one or several, such as `makes`."""
    raise NotImplementedError


class Workspace:
    """A folder of files. Every name is relative to it, with `/` between parts.

    A pattern is a file name, a folder name ending in `/` for everything below it, or a glob in which `*` stays
    within one part of the path and `**` crosses parts. A name that leaves the workspace, directly or through a
    link, raises `FileProblem`. A pattern matches nothing outside, and removing or replacing a link leaves what it
    points to as it was.
    """

    def __init__(self, path: Path) -> None:
        raise NotImplementedError

    @property
    def path(self) -> Path:
        """The folder on this machine, for code that needs a real path."""
        raise NotImplementedError

    def read(self, name: str) -> str:
        """The file as UTF-8 text. Raise `FileProblem` when it is missing or is not UTF-8."""
        raise NotImplementedError

    def read_bytes(self, name: str) -> bytes:
        raise NotImplementedError

    def json(self, name: str) -> Any:
        """The file as JSON. Raise `FileProblem` when it is missing or does not parse."""
        raise NotImplementedError

    def write(self, name: str, content: str | bytes) -> None:
        """Write a file, making its folders."""
        raise NotImplementedError

    def write_json(self, name: str, value: Any) -> None:
        raise NotImplementedError

    def exists(self, pattern: str) -> bool:
        """Whether any file matches. A folder with no files in it does not count."""
        raise NotImplementedError

    def files(self, *patterns: str) -> list[str]:
        """The names of the files that match any pattern, or of all files, sorted."""
        raise NotImplementedError

    def hashes(self, *patterns: str) -> dict[str, str]:
        """The SHA-256 of each file `files` lists."""
        raise NotImplementedError

    def copy(self, source: str | Path, to: str) -> None:
        """Copy a file or folder to `to`, replacing what is there.

        A `str` source is a name in this workspace. A `Path` source is on this machine.
        """
        raise NotImplementedError

    def remove(self, pattern: str) -> None:
        """Remove the files that match and the folders this empties. Removing nothing is fine."""
        raise NotImplementedError

    def at(self, folder: str) -> Workspace:
        """The workspace that starts at `folder`. It shares its files with this one."""
        raise NotImplementedError

    def fork(self) -> Workspace:
        """A separate copy. Changes to either do not reach the other."""
        raise NotImplementedError

    def adopt(self, other: Workspace, *patterns: str) -> None:
        """Make this workspace equal `other`, or only the files that match `patterns`, in both directions:
        a matching file that `other` lacks is removed here."""
        raise NotImplementedError
