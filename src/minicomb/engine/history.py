"""What the history of an item is given, and what it needs of the place where its views are. docs/dev/history.md has the
rules, and `home.py` the history.

There are two kinds of views. With `copies`, each has a sandbox of its own, and with `layers`, all of them are in one.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from minicomb.engine.trees import CommitId, Committed, File
from minicomb.patterns import Patterns
from minicomb.protocols import ExecResult

KEPT_S = 30 * 24 * 3600
"""How long a provider keeps a save. An item that goes on later starts from nothing."""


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
    name: str | None = None
    """With one, a view that came with a save is found again. No two that are open have the same."""


class View(Protocol):
    """A commit as one agent or command finds it."""

    at: CommitId
    """The commit that it shows when it is opened."""
    memo: Any
    """None for a new view. One that came with a save of the machine has what was last given to `commit` or `move`, as
    JSON has it, and all that it had then: the commit that it showed, and what was changed since."""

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

    async def commit(self, id: CommitId, memo: Any = None) -> Committed:
        """End the reply, and make the commit `id` of what is kept of it. The view goes on from that commit. With a
        `memo`, a save follows soon, also if nothing changed."""
        ...

    async def move(self, to: CommitId, memo: Any = None) -> None:
        """Show another commit from now on. What the view has beside it stays. This comes only after a `commit`, when no
        command ran since."""
        ...

    async def leave(self) -> None:
        """End its processes. If it has a name, the next save has it as it is now, and otherwise this is `close`."""
        ...

    async def close(self) -> None:
        """End its processes and forget what is not in a commit. Closing it twice, or after `leave`, is fine."""
        ...


class Views(Protocol):
    """Where the views of an item are. There are two kinds: `Copies` and `Layers`."""

    async def holds(self) -> Collection[CommitId]:
        """The commits whose contents are where the views are. It starts the machine from its save, if there is one.
        Raise `SaveGone` if the provider does not have the save any more. From then on, there is none."""
        ...

    async def bring(self, files: Collection[File]) -> None:
        """Bring the contents of these files to `Home.brought`."""
        ...

    async def open(self, at: CommitId, spec: ViewSpec) -> View:
        """As `History.open`."""
        ...

    async def close(self) -> Collection[CommitId]:
        """As `History.close`. Return the commits whose contents the last save has."""
        ...
