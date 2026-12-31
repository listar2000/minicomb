"""Pauses items, also those that other commands are running. It is a crash that somebody makes: after the last save
and the end of the machine, `resume` goes on as after any other."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from minicomb.engine.record.events import ItemState, RunState, fold
from minicomb.engine.record.record import Record, RecordWriter
from minicomb.engine.run.call import Run, unwrapped
from minicomb.engine.run.item import stop_left_machines
from minicomb.engine.run.plugins import Plugins
from minicomb.engine.secrets import Secrets
from minicomb.errors import SettingsError
from minicomb.settings import Settings
from minicomb.waiting import in_thread, to_the_end

LIMIT_S = 300
"""How long to wait for the items. A last save may take two minutes, a command or a service that hangs before it another
two, and the end of the machine one."""
_LOOK_S = 0.3


@dataclass
class Pause:
    """What became of the items that had not ended."""

    items: dict[str, ItemState] = field(default_factory=dict)
    """Those that are paused, or that ended before that. Each may still have `kept.machines`, which could not be
    stopped, or be `unsaved`."""
    ran: set[str] = field(default_factory=set)
    """The IDs of those that a command was running. One that has `died` since then has no last save."""
    taken: list[str] = field(default_factory=list)
    """Those with which another command has gone on since then."""
    late: list[str] = field(default_factory=list)
    """Those that are not paused yet. The command that has them is asked to do it."""


async def pause(out: Path, item: str | None = None, on_wait: Callable[[int], None] = lambda count: None) -> Pause:
    """Pause every item in the record in `out` that has not ended, or one `item`, and wait until their machines have
    stopped, for at most `LIMIT_S`. `on_wait` is told for how many items that takes a while.

    The command that runs an item saves and stops it. An item that nobody runs is only marked, and a machine that a
    killed command left in it is stopped. An item with which another command has gone on since then is left to that one.
    A cancellation ends only the waiting for other commands, and this returns what became of the items until then.

    Raise `SettingsError` when all of them have ended, and `MinicombError` for an unknown item."""
    reader = Record(out).follow(item)
    seen = fold(await in_thread(reader.look))
    if item:
        Record(out).item(item, seen)  # Raises an error for an unknown one.
    left = [id for id, each in seen.items.items() if not each.ended]
    if not left:
        words = {"done": "is done", "rejected": "was rejected", "failed": "failed"}
        ended = f"{item} {words[seen.items[item].status]}" if item else "every item has ended"
        raise SettingsError(f"{ended}, so there is nothing to pause")
    paused = Pause(ran={id for id in left if seen.items[id].status == "running"})
    # Those that run come last. Otherwise, the place of one could go to another that is not asked for yet.
    left.sort(key=lambda id: id in paused.ran)
    whose = {id: seen.items[id].queued_by for id in left}
    """The command to which each item belongs. One that is just beginning may not have queued it yet."""
    pauses = {id: seen.items[id].pauses for id in left}
    starts = {id: len(seen.items[id].ran(0)) for id in left}
    record = RecordWriter(out, Secrets([]), RunState())
    run = Run(Settings(), Plugins(Settings()), record, None)
    until = time.monotonic() + LIMIT_S

    async def stop_left(id: str) -> None:
        await stop_left_machines(run, record.item(id), until - time.monotonic())
        record.item(id).close()

    async def take_or_ask(group: asyncio.TaskGroup) -> None:
        for id in [*left]:
            is_taken = id not in reader.live and await in_thread(record.item(id).take)
            item = (record.state if is_taken else seen).items[id]
            whose[id] = whose[id] or item.queued_by
            if item.queued_by != whose[id]:
                record.item(id).close()
                paused.taken.append(id)
            elif is_taken:
                if len(item.ran(0)) > starts[id]:  # It started before it could be asked to pause.
                    paused.ran.add(id)
                if not item.ended and item.pauses == pauses[id]:  # Otherwise its command has done it.
                    run.publish("item_stopped", id, how="paused")
                paused.items[id] = item
                group.create_task(to_the_end(stop_left(id)))
            else:
                if whose[id]:
                    await in_thread(Record(out).ask_to_pause, id, whose[id])
                continue
            left.remove(id)

    try:
        async with asyncio.TaskGroup() as group:
            while True:
                await to_the_end(take_or_ask(group))
                if not left or time.monotonic() > until:
                    break
                on_wait(len(left))
                await asyncio.sleep(_LOOK_S)
                for event in await in_thread(reader.look):
                    seen.apply(event)
    except asyncio.CancelledError:
        pass  # By now, each item is asked for, and each machine that was taken over has stopped, or its time was up.
    except ExceptionGroup as group:
        raise unwrapped(group) from group
    finally:
        record.close()
    paused.items = {id: record.state.items[id] for id in paused.items}
    paused.late = left
    return paused
