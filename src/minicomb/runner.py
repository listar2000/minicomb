"""Runs a pipeline over items. The CLI is the public way to do this."""

from __future__ import annotations

from collections.abc import Callable, Collection
from pathlib import Path
from typing import Literal

from minicomb.events import Event, RunState
from minicomb.settings import Settings
from minicomb.step import Step


def load_pipeline(reference: str) -> Step:
    """Import the step that `file.py:name` or `package.module:name` names. Raise `SettingsError` if it is not one."""
    raise NotImplementedError


def check_run(pipeline: Step, items: Path | None, settings: Settings, *, only: Collection[str] = ()) -> list[str]:
    """The IDs of the items that `run_pipeline` would run in a new record. Start nothing, and raise `SettingsError` for
    what it would."""
    raise NotImplementedError


async def run_pipeline(
    pipeline: Step,
    items: Path | None,
    out: Path,
    settings: Settings,
    *,
    on_event: Callable[[Event], None] | None = None,
    only: Collection[str] = (),
    again: Collection[Literal["rejected", "failed"]] = ("failed",),
    redo: Collection[str] = (),
) -> RunState:
    """Run `pipeline` once for each folder in `items` and keep the record in `out`. See docs/record.md for resuming.

    `items` None gives one item named `item` with an empty workspace. The folders in `items` are never changed.
    One item's rejection or failure does not stop the others. An item that already ended keeps its status, unless
    `again` names that status. `redo` names steps whose saved calls are not reused; an item that called one runs again
    however it ended.

    Raise `SettingsError` before anything starts when `only` or `redo` names something unknown, when `items` has no
    folders, when the settings' `pipeline` table does not fit the pipeline's arguments, when an endpoint's key is not
    set, or when `out` holds the record of another pipeline or belongs to a live run. On cancellation, stop every
    sandbox and end the record.
    """
    raise NotImplementedError
