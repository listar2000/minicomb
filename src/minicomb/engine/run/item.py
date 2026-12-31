"""The life of one item: its history and the machine that holds it, starting again when that is lost, and what comes
home at the end. contributing/history.md has the rules, from F1 to F9."""

from __future__ import annotations

import asyncio
import inspect
import shutil
import sysconfig
import time
import traceback
from collections.abc import Coroutine
from contextlib import suppress
from dataclasses import asdict, dataclass, replace
from math import inf
from pathlib import Path
from typing import Any

from minicomb.engine.files.history import KEPT_S
from minicomb.engine.files.home import History
from minicomb.engine.files.line import commit_of, main_workspace
from minicomb.engine.files.trees import committed, kinds_of, new_id
from minicomb.engine.record.events import Status
from minicomb.engine.record.kept import Machine, worth
from minicomb.engine.record.record import LAST_ATTEMPT, OUTPUT, WORKSPACE, ItemWriter, readable
from minicomb.engine.run.call import Call, Life, Run
from minicomb.engine.run.codec import versions_in
from minicomb.engine.run.context import on_made, repeating, saved_command
from minicomb.engine.run.step import Step, needs_of
from minicomb.errors import Reject, TransientError, told_by
from minicomb.folders import copy_folder, new_folder, scratch
from minicomb.settings import DEFAULT, load_plugin
from minicomb.waiting import in_thread, to_the_end
from minicomb.workspace import KeptFolder, Version, Workspace

_STOP_LIMIT_S = 120
"""How long an item waits for the end of a machine that an earlier run left."""

_PATIENCE = 3
"""An item gives up after so many starts, one after the other, that found no more to reuse than the one before."""


async def stop_left_machines(run: Run, item: ItemWriter, limit_s: float = inf) -> None:
    """Stop the sandboxes that an earlier run left when it was killed. One that cannot be stopped in two minutes, or in
    `limit_s`, stays in the record, so that the page of the run can name it."""
    repeat = repeating(Call(run, Life(item)))

    async def stop(id: str, machine: Machine) -> None:
        with suppress(Exception):
            provider = load_plugin("sandbox", machine.use, machine.options)

            async def stop_once() -> None:
                try:
                    await provider.stop(id)
                except TransientError:  # Its text may hold a key, and `run` need not know the keys of this item.
                    raise TransientError(f"{machine.use} could not stop the sandbox") from None

            async with asyncio.timeout(min(limit_s, _STOP_LIMIT_S)):
                await repeat(stop_once)
            run.publish("machine_stopped", item.id, id=id)

    await asyncio.gather(*(stop(id, machine) for id, machine in item.kept.machines.items()))


async def run_item(run: Run, id: str, pipeline: Step) -> None:
    """Run the pipeline on the input of an item, and write down how the item ended. When its machine is lost, it starts
    again and reuses what it had finished."""
    folder = new_folder()
    scratch.set(folder)
    try:
        await _Item(run, run.record.item(id), pipeline).run()
    finally:
        await in_thread(shutil.rmtree, folder, ignore_errors=True)


@dataclass(frozen=True)
class _End:
    """How an item ended."""

    status: Status
    reason: str | None = None
    problems: tuple[str, ...] = ()
    value: Any = None
    error: BaseException | None = None
    """What the pipeline raised."""


class _MachineLostError(Exception):
    """What was going on has no result, because the machine is lost."""


class _Item:
    def __init__(self, run: Run, item: ItemWriter, pipeline: Step) -> None:
        self._run = run
        self._item = item
        self._pipeline = pipeline
        self._found: list[int] = []
        """How many finished calls and replies each start found."""
        self._why_lost = ""
        limit_s = run.settings.run.item_timeout_s
        used_s = run.record.state.items[item.id].used_s
        self._until = None if limit_s is None else asyncio.get_running_loop().time() + limit_s - used_s
        """When its time is up, by the clock of the event loop."""

    async def run(self) -> None:
        while True:
            self._found.append(0)
            try:
                return await self._start()
            except _MachineLostError:
                last = self._found[-_PATIENCE:]
            if len(last) == _PATIENCE and last == sorted(last, reverse=True):
                told = f"its machine was lost {len(self._found)} times without getting any further in between"
                return await self._end(_End("failed", f"{told}; the last time, {self._why_lost}"))

    async def _start(self) -> None:
        """The item from a start to its end. Raise `_MachineLostError` when it has to start again."""
        self._run.publish("item_started", self._item.id)
        life = Life(self._item)
        try:
            history = await in_thread(self._history, life)  # It looks through the commits that are there.
        except OSError as error:  # Such as a full disk, after which it goes on.
            return await self._end(_End("failed", f"{self._item.history} cannot be opened: {error}"))
        except Exception as error:
            told = f"{self._item.history} is damaged ({error}); without this folder, the item makes again what needs it"
            return await self._end(_End("failed", told))
        is_late = False
        try:
            try:
                end = await self._carry(life, history, self._call_pipeline(life, history), self._until)
            except TimeoutError:
                end = _End("failed", f"it took longer than {self._run.settings.run.item_timeout_s:g} s")
                is_late = True
            try:  # Now it has as long as it needs, unless it has to start again.
                end = await self._carry(life, history, self._bring_home(life, history, end))
            except _MachineLostError:
                if not is_late:  # Otherwise it ends without its files.
                    raise
            await self._end(end)
        finally:
            self._found[-1] += life.replies_found
            await self._close(life, history)

    def _history(self, life: Life) -> History:
        item, plugins, table = self._item, self._run.plugins, self._run.settings.sandbox(DEFAULT)
        provider = plugins.get("sandbox", DEFAULT)
        machine: dict[str, Any] = {"use": table.use, "options": readable(table.options)}

        def note_machine(id: str, runs: bool) -> None:
            if runs:
                self._run.publish("machine_runs", item.id, id=id, **machine)
            else:
                self._run.publish("machine_stopped", item.id, id=id)

        def note_save(save: str, settings: str, seconds: float) -> None:
            about: dict[str, Any] = {"settings": settings, "until": time.time() - seconds + KEPT_S, "seconds": seconds}
            self._run.publish("machine_saved", item.id, save=save, **about, **machine)

        def note_unsaved(why: str) -> None:
            self._run.publish("save_failed", item.id, error=why)

        def lose(why: str) -> None:
            if life.over.is_set():  # Only the last save was still going on.
                return note_unsaved(why)
            self._why_lost = why
            life.lose()  # This comes first, because the disk may be too full for the event.
            self._run.publish("machine_lost", item.id, error=why)

        return History(
            folder=item.history,
            provider=provider,
            spec=plugins.spec_for_agents,
            secrets=self._run.record.secrets,
            repeat=repeating(Call(self._run, life)),
            saved=(save.id, save.settings) if (save := item.kept.save) else None,
            on_machine=note_machine,
            on_saved=note_save,
            on_lost=lose,
            on_unsaved=note_unsaved,
        )

    async def _carry[T](
        self, life: Life, history: History, work: Coroutine[Any, Any, T], until: float | None = None
    ) -> T:
        """What `work` gives. It is cancelled, and this raises when it has ended, if its time is up, if the run stops,
        or if the machine is lost. Then the history is closed at once, because some work goes on until that happens.

        If the run stops while `work` still cleans up, that is what counts, and nothing starts again."""
        working, losing = asyncio.create_task(work), asyncio.create_task(life.settled.wait())
        broke_off: BaseException | None = None
        while not working.done():
            why: BaseException | None = None
            try:
                if losing.done():
                    await self._close(life, history)
                async with asyncio.timeout_at(None if broke_off else until):
                    both = {working} if losing.done() else {working, losing}
                    await asyncio.wait(both, return_when=asyncio.FIRST_COMPLETED)
            except (TimeoutError, asyncio.CancelledError) as error:
                why = error
            if losing.done() and not working.done():
                why = why or _MachineLostError()
            if why and not broke_off:  # A second cancellation would interrupt it while it cleans up.
                working.cancel()
            if not broke_off or isinstance(why, asyncio.CancelledError):
                broke_off = why
        losing.cancel()
        if broke_off:
            raise broke_off from None if working.cancelled() else working.exception()
        return working.result()

    async def _close(self, life: Life, history: History) -> None:
        """Let the history finish its last save and stop its machine. Closing twice is fine."""
        if not life.over.is_set():
            life.over.set()
            # How the item ended does not depend on this. A machine that still runs stays in the record.
            with suppress(Exception):
                await to_the_end(history.close())

    async def _call_pipeline(self, life: Life, history: History) -> _End:
        call = Call(self._run, life)
        try:
            kept = self._item.kept
            needed, before = sorted(kept.commits()), worth(kept.calls.values())
            there = await history.has(needed) if needed else []
            if gone := [commit for commit, is_there in zip(needed, there, strict=True) if not is_there]:
                count = before - worth(kept.without(gone).values())
                self._run.publish("calls_gone", self._item.id, commits=gone, count=count)
            self._found[-1] = worth(kept.calls.values())
            await in_thread(self._item.start)
            entry, needs = self._item.entry, needs_of(self._pipeline)
            first = await history.begin(entry.path, new_id(), needs.place(entry), may_differ=False)
            files = {file.name: file for file in await history.files(first)}
            begun = committed(first, kinds_of({*files}, {}, files))
            self._run.publish("committed", self._item.id, **asdict(begun))
            life.workspace = main_workspace(
                history,
                first,
                repeat=repeating(call),
                run=saved_command,
                on_made=on_made,
            )
            arguments = {**self._run.settings.pipeline, **({} if entry.prompt is None else {"prompt": entry.prompt})}
            async with call.running():
                return _End("done", value=await self._pipeline(life.workspace, **arguments))
        except (Exception, asyncio.CancelledError) as error:  # Nobody asks this when the item itself is cancelled.
            return _end_after(error)

    async def _bring_home(self, life: Life, history: History, end: _End) -> _End:
        """Bring the files of the item here, and give its value as a person reads it."""
        if end.status == "done":
            output = await in_thread(self._item.new_folder, OUTPUT)
            try:
                names = {id(version): await version.files() for version in versions_in(end.value)}
                await history.deliver(commit_of(_version(life.left)), self._pipeline.writes, output)
                return replace(end, value=readable(end.value, lambda version: names[id(version)]))
            except Exception as error:
                end = _end_after(error)
                await in_thread(shutil.rmtree, output, ignore_errors=True)  # The disk may be full.
        try:
            if life.left:
                await _fetch(history, _version(life.left), await in_thread(self._item.new_folder, WORKSPACE))
            if isinstance(end.error, Reject) and (attempt := end.error.version):
                await _fetch(history, attempt, await in_thread(self._item.new_folder, LAST_ATTEMPT))
        except Exception as error:
            return replace(end, reason=f"{end.reason}\nIts files could not be brought here: {told_by(error)}")
        return end

    async def _end(self, end: _End) -> None:
        ended: dict[str, Any] = {
            "status": end.status,
            "reason": end.reason,
            "problems": end.problems,
            "value": end.value,
        }
        at = time.time()

        async def write() -> None:
            await in_thread(self._item.end, ended, at)
            self._run.publish("item_ended", self._item.id, at=at, **ended)

        await to_the_end(write())  # Both or none, also when the run stops now.


def _version(files: Workspace | Version | None) -> Version:
    assert files
    return files.version if isinstance(files, Workspace) else files


async def _fetch(history: History, version: Version, to: Path) -> None:
    if isinstance(version.source, KeptFolder):
        await in_thread(copy_folder, version.source.path / version.folder, to)
    else:
        await history.fetch(commit_of(version), None, to, version.folder)


def _end_after(error: BaseException) -> _End:
    """How an item ends that raised `error`."""
    if isinstance(error, Reject):
        return _End("rejected", error.reason, error.problems, error=error)
    if isinstance(error, asyncio.CancelledError):
        told = f"a task that the pipeline waited for was cancelled{_place_in_pipeline(error)}"
        return _End("failed", told, error=error)
    return _End("failed", told_by(error) + _place_in_pipeline(error), error=error)


# `inspect` shows where Python's own library is. With Homebrew's Python, `sysconfig` names another path to it.
_LIBRARIES = (
    str(Path(__file__).parents[2]),
    str(Path(inspect.__file__).parent),
    *(sysconfig.get_path(name) for name in ("purelib", "platlib")),
)


def _place_in_pipeline(error: BaseException) -> str:
    """Where the pipeline's own code raised `error` or called what did, such as ` (trips.py:31, in draft)`."""
    frames = traceback.extract_tb(error.__traceback__)
    own = [frame for frame in frames if Path(frame.filename).is_file() and not frame.filename.startswith(_LIBRARIES)]
    return f" ({Path(own[-1].filename).name}:{own[-1].lineno}, in {own[-1].name})" if own else ""
