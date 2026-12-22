"""The record: the folder that holds everything a run did. See docs/record.md."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from minicomb.events import Event, RunState, Status
from minicomb.protocols import Message
from minicomb.workspace import Workspace


@dataclass(frozen=True)
class CallRecord:
    """One saved call of an item."""

    name: str
    """What was called: a step's name, `<agent>.work`, `verify` or `solve`."""
    step: str
    outcome: Literal["done", "rejected"]
    files: Workspace
    """The workspace after the call, or the last attempt's files when it was rejected."""
    problems: tuple[str, ...]
    messages: tuple[Message, ...]
    """The chat, for a call that had one."""


@dataclass(frozen=True)
class ItemRecord:
    id: str
    status: Status
    reason: str | None
    problems: tuple[str, ...]
    value: Any
    """What the pipeline returned."""
    workspace: Workspace
    """The item's files after the last step that finished."""
    calls: Sequence[CallRecord]
    """In the order they finished."""


@dataclass(frozen=True)
class Record:
    path: Path

    @property
    def live(self) -> bool:
        """Whether a process is running it now. A record that is neither live nor ended belongs to a run that died."""
        raise NotImplementedError

    def events(self) -> list[Event]:
        """Every event so far. A last line cut short by a crash is left out."""
        raise NotImplementedError

    def state(self) -> RunState:
        raise NotImplementedError

    def item(self, id: str) -> ItemRecord:
        """Raise `MinicombError` for an unknown item, naming the known ones."""
        raise NotImplementedError


def open_record(path: Path) -> Record:
    """Raise `MinicombError` when `path` holds no record."""
    raise NotImplementedError
