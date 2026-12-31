"""Bringing back the files of a version of an item, also when the machine that held them is gone.

A history that lies in the record is only copied from. Otherwise a machine starts from the item's last save, only for
this. Nothing is written to the record, because a run may be using it.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path

from minicomb.engine import item
from minicomb.engine.copies import Copies
from minicomb.engine.home import History
from minicomb.engine.kept import Save
from minicomb.engine.plugins import spec_of
from minicomb.engine.record import Record
from minicomb.engine.secrets import Secrets
from minicomb.engine.trees import CommitId
from minicomb.errors import MinicombError, SaveGone, SettingsError, TransientError, instead
from minicomb.settings import SandboxSettings, load_plugin
from minicomb.waiting import to_the_end

LIFETIME_S = 3600
"""How long the machine may live that is started for this. It ends then by itself, also if this computer has died."""


async def fetch(record: Record, id: str, version: str, to: Path) -> list[str]:
    """Put the files of a version of the item `id` into the folder `to`, which has to be new or empty. `version` is its
    ID, or a beginning of it that no other has. Return the IDs of sandboxes that were started and could not be stopped.
    They end by themselves after `LIFETIME_S`.

    Raise `MinicombError` when there is no such version, or when its files are gone."""
    record.item(id)  # Raises an error for an unknown one.
    commit = _find(record, id, version)
    if to.exists() and not (to.is_dir() and next(to.iterdir(), None) is None):
        raise SettingsError(f"{to} is not an empty folder; name another one")
    left = set[str]()
    if not await _try(record, id, None, commit, to, left):
        await _fetch_from_save(record, id, commit, to, left)
    to.mkdir(parents=True, exist_ok=True)  # A version may have no files.
    return sorted(left)


def _find(record: Record, id: str, version: str) -> CommitId:
    ids = [each.id for each in record.versions(id)]
    found = [each for each in ids if version and each.startswith(version)]
    if len(found) > 1:
        raise MinicombError(f"{len(found)} versions of {id} begin with {version}; write more of the ID")
    if not found:
        raise MinicombError(f'{id} has no version "{version}"; {instead("", [each[:7] for each in ids])}')
    return found[0]


async def _fetch_from_save(record: Record, id: str, commit: CommitId, to: Path, left: set[str]) -> None:
    short, save = commit[:7], record.item(id).kept.save
    while save and time.time() < save.until:
        try:
            if await _try(record, id, save, commit, to, left):
                return
        except SaveGone:
            before, save = save, record.item(id).kept.save
            if save != before:  # A run that goes on has made a newer one meanwhile.
                continue
            raise MinicombError(
                f"the files of {id} are gone: {before.machine.use} was to keep them until {_day(before.until)}, and "
                "does not have them any more"
            ) from None
        raise MinicombError(
            f"the last save of {id} does not have version {short}: it is newer than the save, or it was lost with the "
            "machine that held it"
        )
    if save:
        raise MinicombError(
            f"the files of {id} are gone: {save.machine.use} kept them until {_day(save.until)}, so version {short} "
            "cannot be brought back"
        )
    raise MinicombError(f"the files of version {short} were lost with the machine of {id}, before its first save")


async def _try(record: Record, id: str, save: Save | None, commit: CommitId, to: Path, left: set[str]) -> bool:
    """Whether the record and the save have the commit. If so, its files are in `to`. A sandbox is in `left` while it
    runs."""

    def lose(_: str) -> None:
        raise TransientError("the machine ended")

    provider = load_plugin("sandbox", save.machine.use, save.machine.options) if save else None
    make = item.history_for(provider) if provider else partial(History, Copies)
    # A provider that keeps the size and the image of what was saved does not look at these. The image is the one that
    # most runs have, so Docker need not fetch it.
    spec = spec_of(SandboxSettings(cpus=1, memory_mb=1024, lifetime_s=LIFETIME_S))
    history = make(
        folder=record.history(id),
        provider=provider,
        spec=lambda: spec,
        secrets=Secrets([]),
        repeat=_repeat,
        saved=(save.id, save.settings) if save else None,
        on_machine=lambda id, runs: left.add(id) if runs else left.discard(id),
        on_saved=lambda *_: None,
        on_lost=lose,
        reads_only=True,
    )
    try:
        if not (await history.has([commit]))[0]:
            return False
        await history.fetch(commit, None, to)
        return True
    finally:
        await to_the_end(history.close())


async def _repeat[T](operation: Callable[[], Awaitable[T]]) -> T:
    """A person waits for this, so it gives up sooner than a run."""
    for wait_s in (2, 5, 10):
        try:
            return await operation()
        except TransientError:
            await asyncio.sleep(wait_s)
    return await operation()


def _day(at: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(at))
