"""The history of an item, as the engine uses it. docs/dev/history.md has the rules that hold for it.

There are two implementations. `copies` keeps every commit as a plain folder on this computer, and gives each view a
sandbox of its own. `layers` keeps the history in one sandbox, in which all views of the item are.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from minicomb.patterns import Patterns
from minicomb.protocols import ExecResult

type CommitId = str


KEPT_S = 30 * 24 * 3600
"""How long a provider keeps a save. An item that goes on later starts from nothing."""


def new_id() -> CommitId:
    """An ID for a commit. Whoever wants the commit chooses it, so that asking twice makes it once."""
    return uuid4().hex


@dataclass(frozen=True)
class File:
    """One file or link of a commit."""

    name: str
    """As `os.fsdecode` gives it, like every name that goes in or out here."""
    size: int
    """In bytes. For a link, how long the path is that it leads to."""
    hash: str
    """The SHA-256 of its content, or for a link, of where it leads."""
    executable: bool = False
    link: str | None = None
    """Where it leads, if it is a link."""


@dataclass(frozen=True)
class Names:
    """Names of files, of which there may be very many."""

    count: int = 0
    first: tuple[str, ...] = ()
    """At most 100 of them, sorted. A name that is no text has `�` in place of what cannot be shown."""


@dataclass(frozen=True)
class Committed:
    """What became of one turn, or of a line that landed."""

    commit: CommitId
    """The one from before, if nothing changed that is kept."""
    changed: Names = Names()
    added: Names = Names()
    """Those of `changed` that the turn or the line did not find when it began."""
    deleted: Names = Names()
    """Those of `changed` that it left no more."""
    put_back: Names = Names()
    left_out: Names = Names()
    parent: CommitId | None = None
    """The commit that `commit` follows, or None for the first one."""
    lands: CommitId | None = None
    """The end of the line that landed, if what it landed on had moved on, so that `commit` has both. `line` fills in
    these two, and a history leaves them out."""


@dataclass(frozen=True)
class Write:
    """Give the file `name` this content. Its folders are made. A file that was executable stays so."""

    name: str
    content: bytes


@dataclass(frozen=True)
class Copy:
    """Make `to` equal `source`, a file or a folder of the commit `of`, or of this one if `of` is None. `.` is
    everything."""

    source: str
    to: str
    of: CommitId | None = None


@dataclass(frozen=True)
class Bring:
    """Make `to` equal a file or folder of this computer."""

    source: Path
    to: str


@dataclass(frozen=True)
class Remove:
    """Remove what `patterns` cover. Removing nothing is fine."""

    patterns: Patterns


type Change = Write | Copy | Bring | Remove


@dataclass(frozen=True)
class Reading:
    """A folder of a commit, to be read beside the workspace."""

    commit: CommitId
    folder: str = "."


@dataclass(frozen=True)
class ViewSpec:
    """What a view shows, and what is kept of it."""

    sees: Patterns = None
    writes: Patterns = ()
    evidence: Sequence[Patterns] = ()
    """What each check of the loop may write. The view shows it too, and may write it only if `writes` covers it."""
    folder: str = "."
    """Which folder of the commit is `/workspace`. The patterns are relative to it."""
    sandbox: str = "default"
    """The settings table that says what it runs on: the image, and how much of the machine it may use."""
    reading: Mapping[str, Path | Reading] = field(default_factory=dict)
    env: Mapping[str, str] = field(default_factory=dict)
    """Variables for every command in the view. No other view can read them."""
    privileged: bool = False
    """Whether its commands have all rights on the machine, as with `docker run --privileged`. Docker needs them."""


class View(Protocol):
    """A commit as one agent or command finds it."""

    async def exec(
        self,
        command: str,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        stdin: str | None = None,
        timeout_s: float | None = None,
        on_output: Callable[[str], None] | None = None,
    ) -> ExecResult:
        """As `Sandbox.exec`. It starts in `/workspace` if `cwd` is None. Several commands can run at once."""
        ...

    async def commit(self, id: CommitId) -> Committed:
        """End the turn, and make the commit `id` of what is kept of it. The view goes on from that commit."""
        ...

    async def move(self, to: CommitId) -> None:
        """Show another commit from now on, before the next turn. What the view has beside it stays."""
        ...

    async def close(self) -> None:
        """End its processes and forget what is not in a commit. Closing twice is fine."""
        ...


class History(Protocol):
    """The history of one item.

    A name that leads out of the folder, directly or through a link, raises `FileProblem`, and so does one with a file
    where a folder has to be. An absolute link always leads out. Links on the way are followed. At the end of a name,
    `read` and `Write` follow one too, and `Copy` and `Bring` take the link itself. A pattern follows none.

    Whatever breaks off on the way is repeated in here, so a `TransientError` comes only from `View.exec`, and then the
    turn may be sent again. On a machine that is lost, every call waits until its task is cancelled or the history is
    closed, and then raises `CancelledError`. `close` returns at once.
    """

    async def begin(self, files: Path | None, id: CommitId) -> CommitId:
        """The first commit, with what is in `files`, or empty. An item that goes on gets the one it had if it began
        with the same files, and `id` is not used."""
        ...

    async def has(self, commits: Sequence[CommitId]) -> Sequence[bool]:
        """Which of these commits are there, for an item that goes on."""
        ...

    async def files(self, at: CommitId, patterns: Patterns = None) -> Sequence[File]:
        """The files and links that `patterns` cover, sorted by name."""
        ...

    async def digest(self, at: CommitId, patterns: Patterns = None) -> str:
        """A hash of the names, contents, links and modes of what `patterns` cover. Every implementation gives the
        same."""
        ...

    async def read(self, at: CommitId, name: str) -> bytes:
        """The content of a file. A link counts as the file that it leads to. Raise `FileProblem` when there is none."""
        ...

    async def fetch(self, at: CommitId, patterns: Patterns, to: Path, folder: str = ".") -> None:
        """Put the files of `folder` that `patterns` cover into the empty local folder `to`. What this computer has
        already does not travel again. A link that leads out of `folder` is left out, because Python would follow it on
        this computer."""
        ...

    async def change(self, at: CommitId, changes: Sequence[Change], id: CommitId) -> None:
        """Make the commit `id` from `at` with these changes, one after the other. All of them, or an error and
        none."""
        ...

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
        """Make the commit `id`: what changed from `base` to `end` and is covered by `only`, on top of `onto`. The
        patterns and the names in the answer are relative to `folder`, and nothing outside it lands. `changed` names
        what landed. What `only` does not cover is in `put_back` if `onto` has it in another version, and otherwise in
        `left_out`.

        If `onto` is `base` and all of it lands, the commit is `end` itself, and if nothing lands, it is `onto`. Raise
        `WorkspaceBusy`, naming the files, when one that has to land is different in `onto` than in both `base` and
        `end`, or would be where another one needs a folder."""
        ...

    async def open(self, at: CommitId, spec: ViewSpec) -> View:
        """A new view of a commit."""
        ...

    async def close(self) -> None:
        """Finish a last save within a time limit, and stop what is running. The history can be opened again until its
        save expires."""
        ...
