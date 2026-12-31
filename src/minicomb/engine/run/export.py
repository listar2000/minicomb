"""Copying files out of a record: the output of its items, or all files of one item as they were at a version."""

from __future__ import annotations

import asyncio
import os
import shutil
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from minicomb.engine.record.events import Status
from minicomb.engine.record.record import OUTPUT, Record
from minicomb.engine.run.call import unwrapped
from minicomb.engine.run.fetch import fetch
from minicomb.errors import MinicombError, SettingsError
from minicomb.folders import copy_folder
from minicomb.waiting import in_thread

_AT_ONCE = 8
"""How many items are copied at the same time."""


@dataclass(frozen=True)
class Exported:
    folders: Mapping[str, Path]
    """Where the files of each item are, by its ID."""
    without: Mapping[Status, int]
    """How many items have no output, because they are not done."""
    left: Sequence[str] = ()
    """The IDs of sandboxes that a version needed and that could not be stopped. They end by themselves after a while,
    as `fetch` says."""


async def export(record: Record, to: Path, item: str | None = None, version: str | None = None) -> Exported:
    """Copy the output of each item that is done, or of one `item`, to a folder of its own in `to`. Its name is that of
    the item's output, which the input file can give, or else that of the item. With a `version` of the `item`, copy all
    files that it had then, however the item stands. `version` is an ID, or a beginning of it that no other has.

    The folders come to `to` at the end, when all of them are whole. If anything goes wrong before, or this is
    cancelled, there is none. What is in `to` already is never changed: raise `SettingsError` when one of the folders is
    there. Raise `MinicombError` when there is nothing to export."""
    if version is not None and item is None:
        raise SettingsError(f"{record.path.name} is a run, and only an item has versions")
    state = await in_thread(record.state, item)
    items = [record.item(item, state)] if item else [*state.items.values()]
    without = Counter[Status](each.status for each in items if version is None and each.status != "done")
    names = {each.id: record.output_name(each.id) for each in items if version is not None or each.status == "done"}
    if to.resolve().is_relative_to(record.path.parent.resolve()):  # The names in there would mean two things.
        raise SettingsError(f"{to} is where the runs are; choose another --to")
    if to.exists() and not to.is_dir():
        raise SettingsError(f"{to} is not a folder; choose another --to")
    for id, name in [*names.items()]:
        if os.path.lexists(to / name):
            if version is not None or await in_thread(_is_free, record, id):
                raise _taken(to / name)
            without["running"] += 1  # A command is working on it, so it is left out also if that ends now.
            del names[id]

    left: list[str] = []
    places, was_there, new = asyncio.Semaphore(_AT_ONCE), to.exists(), to / f".export-{uuid4().hex}"

    async def copy(id: str) -> None:
        async with places:
            if version is not None:
                left.extend(await fetch(record, id, version, new / id))
            elif (status := await in_thread(_copy_output, record, id, new / id)) != "done":
                without[status] += 1
                del names[id]

    try:
        if names:
            new.mkdir(parents=True)
            async with asyncio.TaskGroup() as group:
                for id in [*names]:
                    group.create_task(copy(id))
        if not names:
            told = f"{item} is {next(iter(without))}" if item else f"no item in {record.path.name} is done"
            raise MinicombError(f"{told}, and only an item that is done has an output")
        await in_thread(_put, [(new / id, to / name) for id, name in names.items()])
    except ExceptionGroup as error:
        raise unwrapped(error) from error
    finally:
        await in_thread(_clean, new, None if was_there else to)
    return Exported({id: to / name for id, name in names.items()}, without, left)


def _is_free(record: Record, id: str) -> bool:
    with record.held(id) as is_held:
        return is_held


def _copy_output(record: Record, id: str, to: Path) -> Status:
    """Copy the output of an item if it is still done, and return its status."""
    with record.held(id) as is_held:
        if not is_held:
            return "running"
        status = record.item(id).status
        if status == "done":
            output = record.folders(id).get(OUTPUT)
            if not output or output.is_symlink() or not output.is_dir():
                raise MinicombError(f"the output of {id} is gone from {record.path}")
            copy_folder(output, to)
        return status


def _put(moves: Iterable[tuple[Path, Path]]) -> None:
    """Move each folder to its place, or none if one of the places is taken. If another program puts something into a
    place at the same moment, that one and those after it are not moved."""
    made: list[tuple[Path, Path]] = []
    for new, place in moves:
        try:
            place.mkdir()  # Of two exports at once, only one can make it.
        except OSError as error:
            for _, mine in made:
                with suppress(OSError):  # Another program has put something there.
                    mine.rmdir()
            if isinstance(error, FileExistsError):
                raise _taken(place) from None
            raise
        made.append((new, place))
    for number, (new, mine) in enumerate(made):
        try:
            new.rename(mine)
        except OSError:
            for _, empty in made[number:]:
                with suppress(OSError):  # What the other program has put there stays.
                    empty.rmdir()
            raise


def _clean(new: Path, to: Path | None) -> None:
    """Delete what is unfinished, and `to` if nothing came into it."""
    shutil.rmtree(new, ignore_errors=True)
    if to:
        with suppress(OSError):  # It is not empty, or was never made.
            to.rmdir()


def _taken(place: Path) -> SettingsError:
    return SettingsError(f"{place} is there already; choose another --to")
