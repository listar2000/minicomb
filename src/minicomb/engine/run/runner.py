"""Runs a pipeline over items. The CLI is the public way to do this."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import math
import re
import shutil
import sys
import time
from collections import deque
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from minicomb.engine.record.events import Event, ItemState, Plan, RunState, fold
from minicomb.engine.record.inputs import Entry
from minicomb.engine.record.names import RUNS, STARTING, to_paste
from minicomb.engine.record.record import (
    Command,
    Record,
    RecordWriter,
    asked_for,
    make_item,
    new_run,
    places_in,
    write_input_file,
)
from minicomb.engine.run.call import Run, unwrapped
from minicomb.engine.run.item import run_item, stop_left_machines
from minicomb.engine.run.plugins import Plugins, key_of
from minicomb.engine.run.preflight import check_settings
from minicomb.engine.run.step import Step, needs_of
from minicomb.engine.secrets import Secrets
from minicomb.errors import SettingsError, instead, nearest
from minicomb.folders import files_and_links
from minicomb.settings import DEFAULT, Settings
from minicomb.waiting import in_thread


def load_pipeline(reference: str, folder: Path = Path()) -> Step:
    """Import the step that `file.py:name` or `package.module:name` names, as seen from `folder`. Raise `SettingsError`
    if it is not one.

    An error in the pipeline's own code comes through as it is.
    """
    source, colon, name = reference.rpartition(":")
    if reference.endswith(".py"):
        source, name = reference, ""
    elif not colon:
        raise SettingsError(f"{reference}: name the pipeline as file.py:name or package.module:name")
    module = _import_file(folder / source) if source.endswith(".py") else _import_module(source, folder)
    found = getattr(module, name, None)
    if not isinstance(found, Step):
        steps = [known for known, value in vars(module).items() if isinstance(value, Step)]
        if not name and steps:
            raise SettingsError(f"{source}: say which step, such as {source}:{steps[-1]}; {instead('', steps)}")
        raise SettingsError(f'{source} has no step "{name}"; {instead(name, steps)}')
    return found


@dataclass(frozen=True)
class How:
    """How an item runs."""

    pipeline: Step
    settings: Settings
    command: Command | None = None
    """What someone typed to start it. The record keeps it, so that the command line can go on with the item."""


async def check_run(
    pipeline: Step,
    items: Sequence[Entry],
    records: Path,
    settings: Settings,
    *,
    key_files: Sequence[Path] = (),
    may_start: bool = False,
) -> Plugins:
    """Raise `SettingsError` for what `run_pipeline` would. Without `may_start`, start nothing, so what only a try shows
    stays open."""
    plugins = _plugins_for(pipeline, settings)
    secrets = secrets_of([plugins])
    for entry in items:
        _check_input(pipeline, entry, secrets)
        if entry.folder and places_in(entry.folder, [records / RUNS]) & {".", RUNS}:  # Without its runs, it is empty.
            told = f"{entry.folder} is where the runs are, so it cannot be an input; choose another --records"
            raise SettingsError(secrets.clean(told))
        if entry.file and entry.file.resolve() in [file.resolve() for file in key_files]:
            raise SettingsError(secrets.clean(f"{entry.file} has your keys, so it cannot be an input"))
    await in_thread(check_names, items, private_files(records, key_files), secrets)
    await check_settings([plugins], may_start=may_start)
    return plugins


def private_files(records: Path, key_files: Iterable[Path]) -> list[Path]:
    """What no copy of an input gets: the runs, because a run would get a copy of itself and of all others, and the
    files with the keys of whoever started it."""
    return [records / RUNS, *(file for file in key_files if file.is_file())]


def items_to_resume(
    out: Path, item: str | None = None, *, rejected: bool = False, redo: Collection[str] = ()
) -> list[str]:
    """The IDs of the items that `resume` would run. It takes the same arguments."""
    return _plan(out, item, rejected, redo)[1].items


def _plan(out: Path, item: str | None, rejected: bool, redo: Collection[str]) -> tuple[RunState, Plan]:
    """The state of the record in `out`, or of one `item`, and what to do with it. Raise `SettingsError` for a step in
    `redo` that no item called, and when others have all the items that are left to run."""
    reader = Record(out).follow(item)
    state = fold(reader.look())
    if item:
        Record(out).item(item, state)  # Raises an error for an unknown one.
    called = sorted(set().union(*(item.kept.steps for item in state.items.values())))
    if unknown := [name for name in redo if name not in called]:
        raise SettingsError(
            f"no item in {out.name} has called {', '.join(unknown)}; they called {', '.join(called) or 'none'}"
        )
    plan = Plan()
    for id, each in state.items.items():
        if _has_to_run(each, rejected, redo):
            (plan.in_use if id in reader.live else plan.items).append(id)
            if id not in reader.live and each.status == "done":
                plan.replaced.append(id)
    if plan.in_use and not plan.items:
        raise _all_in_use(out, plan.in_use)
    # Those that failed go last, because they may do it again, and then no more start.
    plan.items.sort(key=lambda id: state.items[id].status == "failed")
    return state, plan


def _all_in_use(out: Path, ids: Sequence[str]) -> SettingsError:
    follow = to_paste("show", out, ids[0] if len(ids) == 1 else out.name, "--follow")
    return SettingsError(f"{', '.join(ids)}: in use by another command. To follow that one:\n\n  {follow}")


def _check_saves(state: RunState, ways: Mapping[str, _Way]) -> None:
    """Raise `SettingsError` when another sandbox provider has the save of an item that is about to run."""
    for id, way in ways.items():
        if not (save := state.items[id].kept.save):
            continue
        if save.machine.use != way.run.settings.sandbox(DEFAULT).use:
            raise SettingsError(
                f"{save.machine.use} has the files of {id}, and sandbox.{DEFAULT} says something else now; go on with "
                f'`use = "{save.machine.use}"` and its `options`, or start a new run'
            )


def _has_to_run(item: ItemState, rejected: bool, redo: Collection[str]) -> bool:
    return (
        not item.ended
        or item.status == "failed"
        or (rejected and item.status == "rejected")
        or not item.kept.steps.isdisjoint(redo)
    )


_LOOK_S = 1
"""How often to look whether someone asked to pause an item."""

_ALIKE = 3
"""After so many items in a row that failed for the same reason, no more start. A service may answer nobody any more, or
the pipeline has a bug, and each further item would cost time and money only to fail in the same way."""

_BUSY_LIMIT_S = 30
"""How long to wait for an item that another program only looks at."""


async def run_pipeline(
    pipeline: Step,
    items: Sequence[Entry],
    records: Path,
    settings: Settings,
    *,
    key_files: Sequence[Path] = (),
    on_run: Callable[[Path], None] | None = None,
    on_event: Callable[[Event], None] | None = None,
    command: Command | None = None,
) -> RunState:
    """Start a run: draw a name for it and for each of the `items`, and make them in `records/runs`, each with a copy of
    its file or folder. Tell `on_run` the folder of the run. Then do for each item what `resume` does.

    What the `items` name is never changed, and not needed any more once the first item has started. If a folder of
    theirs has `records` in it, the copy is without the runs there. It is also without the `key_files`, which have the
    keys of whoever starts this. `command` is what someone typed to start it.

    Raise `SettingsError` before anything starts when an item is not what the pipeline needs, or is `records` or a key
    file itself, when the name of a file, an output or one that was drawn holds a key, when two items have the same
    output, when the disk is too small for the copies, when the settings' `pipeline` table does not fit the pipeline's
    arguments, when the key of a provider or a variable in a `pass_env` is not set, when a provider or the service of a
    sandbox cannot be made, or when the settings cannot work together.
    """
    records = records.absolute()  # A step may change the current folder.
    plugins = await check_run(pipeline, items, records, settings, key_files=key_files, may_start=True)
    how = How(pipeline, settings, command)
    secrets = secrets_of([plugins])
    asked = asked_for(pipeline.name, settings, command, secrets)
    private = private_files(records, key_files)
    queued = []
    with new_run(records, len(items)) as (new, names):
        entries = dict(zip(names, items, strict=True))
        out = new.with_name(new.name.removeprefix(STARTING))
        await in_thread(_check_space, items, records, private)
        outputs = {entry.output.casefold() for entry in items if entry.output}  # The name of an item is one too.
        if not outputs.isdisjoint(names) or any(map(secrets.are_in_name, (out.name, *names))):
            raise SettingsError("a name was drawn that holds a key or is an output already; start the run again")
        for id, entry in entries.items():  # One at a time, so that a cancellation comes through after each.
            queued.append(await in_thread(make_item, new / id, entry, asked, secrets, private))
        await in_thread(write_input_file, new, entries, secrets)
    if on_run:
        on_run(out)
    # Not read from the record, where another command may have run an item by now.
    return await _go_on(out, fold(queued), Plan([*entries]), dict.fromkeys(entries, how), [plugins], on_event=on_event)


async def resume(
    out: Path,
    hows: Mapping[str, How],
    item: str | None = None,
    *,
    on_event: Callable[[Event], None] | None = None,
    rejected: bool = False,
    redo: Collection[str] = (),
    seen: RunState | None = None,
) -> RunState:
    """Go on with the items of the record in `out`, or with one `item`. See docs/run/record.md for what is reused.

    An item that ended keeps its status, unless it failed, or was `rejected` and that is asked for. `redo` names steps
    whose saved calls are not reused; an item that called one runs again however it ended. Of these items, those run
    that `hows` names, each as it says there. One item's rejection or failure does not stop the others. When several in
    a row fail in the same way, no more items start.

    Several of these can work in one record at the same time. Each leaves alone what another one is working on, and what
    another one has chosen since then, or since the record was as `seen`, if `hows` were made from that. The state that
    this returns is without those items.

    Raise `SettingsError` before anything starts when `redo` names something unknown, when other commands have all the
    items that are left, when the items have different keys, and as `run_pipeline` for the settings and for what the
    pipeline needs. Cancellation pauses each item that runs, as `engine/run/pause.py` does with one: it saves its
    history, stops its sandboxes, and tells each of its services to stop.
    """
    state, plan = await in_thread(_plan, out, item, rejected, redo)
    # Those that did not have to run when `hows` were made from `seen` are of another command.
    in_use = [id for id in plan.items if seen and id not in hows]
    plan = replace(plan, items=[id for id in plan.items if id in hows], in_use=[*plan.in_use, *in_use])
    different = _different(hows[id] for id in plan.items)
    plugins = [_plugins_for(how.pipeline, how.settings) for how in different]
    whose = [[id for id in plan.items if hows[id] is how] for how in different]
    _check_same_keys(out, zip(plugins, whose, strict=True))
    secrets = secrets_of(plugins)
    for id in plan.items:  # The pipeline may have changed.
        _check_input(hows[id].pipeline, await in_thread(Record(out).entry, id), secrets, f"{id}: ")
    await check_settings(plugins, may_start=True)
    options: dict[str, Any] = {"seen": seen, "rejected": rejected, "redo": redo}
    return await _go_on(out, state, plan, hows, plugins, on_event=on_event, **options)


@dataclass(frozen=True)
class _Way:
    """`How`, ready to run."""

    run: Run
    pipeline: Step
    asked: Mapping[str, Any]
    """What `item.json` says of it."""


def _different(hows: Iterable[How]) -> list[How]:
    """Each of them once. Many items have the same object."""
    return [*{id(how): how for how in hows}.values()]


async def _go_on(
    out: Path,
    state: RunState,
    plan: Plan,
    hows: Mapping[str, How],
    plugins: Sequence[Plugins],
    *,
    on_event: Callable[[Event], None] | None,
    seen: RunState | None = None,
    rejected: bool = False,
    redo: Collection[str] = (),
) -> RunState:
    """Run the items of the `plan`. `plugins` are those of each different one of their `hows`, and `seen` is as for
    `resume`."""
    secrets = secrets_of(plugins)
    record = RecordWriter(out, secrets, state)
    made = {
        id(how): _Way(
            Run(how.settings, each, record, on_event),
            how.pipeline,
            asked_for(how.pipeline.name, how.settings, how.command, secrets),
        )
        for how, each in zip(_different(hows[item] for item in plan.items), plugins, strict=True)
    }
    ways = {item: made[id(hows[item])] for item in plan.items}
    _check_saves(state, ways)
    run = Run(Settings(), Plugins(Settings()), record, on_event)  # For what belongs to no item that runs.
    try:
        before = {id: _progress(seen or state, id) for id in plan.items}
        plan = await _queue(run, ways, plan, before, rejected, redo)
        await _run_items(run, {id: ways[id] for id in plan.items})
    except ExceptionGroup as group:
        raise unwrapped(group) from group
    finally:
        record.close()
    return state


def _progress(state: RunState, id: str) -> tuple[object, ...]:
    """Something that changes when another command queues, starts, pauses or ends an item."""
    item = state.items[id]
    return item.queued_by, len(item.ran(0)), item.status, item.pauses


async def _queue(
    run: Run,
    ways: Mapping[str, _Way],
    plan: Plan,
    before: Mapping[str, object],
    rejected: bool,
    redo: Collection[str],
) -> Plan:
    """Write into each item that this command is going to run it, and clear it for that. Return what is left of the
    plan, because others may have taken some of the items since `_progress` gave what is in `before`. An item that was
    paused since then stays so, and counts as one that this command left undone. An item with a machine to stop stays
    locked from here on, or another command could take it for that, and then nobody would run it."""
    record = run.record
    await in_thread(record.mend)
    queued = Plan(in_use=[*plan.in_use])
    for id in plan.items:
        item = record.item(id)
        is_taken = await in_thread(item.take)
        is_same = _progress(record.state, id) == before[id]
        if not is_taken or not (is_same or record.state.items[id].status == "paused"):
            queued.in_use.append(id)
            item.close()
            continue
        if not queued.items:
            await in_thread(record.begin)
        if is_same:
            pipeline, about = ways[id].pipeline.name, record.state.items[id].input
            # Before the event, so that a kill in between loses no `--set`. After a later one, `take` clears it.
            await in_thread(item.ask, ways[id].asked)
            run.publish(
                "item_queued", id, by=record.id, pipeline=pipeline, input=about, rejected=rejected, redo=[*redo]
            )
            await in_thread(item.clear)
        queued.items.append(id)
        if not item.kept.machines:
            item.close()
    if queued.in_use and not queued.items:
        raise _all_in_use(record.path, queued.in_use)
    queued.replaced.extend(id for id in plan.replaced if id in queued.items)
    run.publish("items_chosen", **vars(queued))
    return queued


async def _run_items(run: Run, ways: Mapping[str, _Way]) -> None:
    """Run the queued items, and stop the sandboxes that earlier runs left in some items."""
    record, state = run.record, run.record.state
    places = asyncio.Semaphore(min((way.run.settings.run.at_once for way in ways.values()), default=1))
    waiting, last = [*ways], deque[str](maxlen=_ALIKE)

    async def stop_left(id: str) -> None:
        item = record.item(id)
        try:
            for _ in range(20):
                if id in ways or await in_thread(item.take):  # `_queue` has kept the lock of its own.
                    return await stop_left_machines(ways[id].run if id in ways else run, item)
                await asyncio.sleep(0.1)  # Someone may only be copying its output.
        finally:
            item.close()

    async def take(id: str) -> bool | None:
        """Take a queued item, unless another command has queued it since, or keeps it busy for too long."""
        until = time.monotonic() + _BUSY_LIMIT_S
        while not await in_thread(record.item(id).take):
            newest = await in_thread(Record(record.path).state, id)
            if newest.items[id].queued_by != record.id:
                return False
            if time.monotonic() > until:
                return None
            await asyncio.sleep(0.05)  # Another command only looks whether there is something to repair.
        return state.items[id].queued_by == record.id

    async def pause_when_asked(id: str, task: asyncio.Task[None]) -> None:
        while True:
            await asyncio.sleep(_LOOK_S)
            if record.item(id).is_to_pause() and state.items[id].status == "running":  # It may have just ended.
                task.cancel()
                return run.publish("item_stopping", id)

    async def run_one(id: str) -> None:
        running = asyncio.current_task()
        assert running
        asking = asyncio.create_task(pause_when_asked(id, running))
        try:
            taken = await take(id)
            if taken is None:
                return
            if state.items[id].status == "paused":  # The record has it from whoever paused it.
                return run.show(Event("item_stopped", time.time(), id, data={"how": "paused"}))
            if not taken:
                return run.publish("item_left", id=id)
            if record.item(id).is_to_pause():
                return run.publish("item_stopped", id, how="paused")
            if state.no_more:  # Since it got its place.
                return
            await run_item(ways[id].run, id, ways[id].pipeline)
            item = state.items[id]
            # Without its numbers, such as the time until a service answers again.
            last.append(re.sub(r"\d+", "", item.reason or "") if item.status == "failed" else "")
            alike = last.count(last[-1]) == _ALIKE and last[-1] and not state.no_more
            if alike and any(each in state.items and state.items[each].status == "waiting" for each in ways):
                run.publish("no_more_items", error=item.reason)
        finally:
            asking.cancel()
            if id in state.items and state.items[id].status == "running":
                run.publish("item_stopped", id, how="paused")
            record.item(id).close()
            places.release()

    async with asyncio.TaskGroup() as group:
        stopping = {id: group.create_task(stop_left(id)) for id in state.machines}
        tasks = [*stopping.values()]
        try:
            while waiting:
                # Its next machine may need what the one before still has. Meanwhile, others can go on.
                id = next((id for id in waiting if id not in stopping or stopping[id].done()), None)
                if id is None:
                    await asyncio.wait([stopping[id] for id in waiting], return_when=asyncio.FIRST_COMPLETED)
                    continue
                await places.acquire()
                if state.no_more:
                    break
                waiting.remove(id)
                tasks.append(group.create_task(run_one(id)))
            if tasks:
                await asyncio.wait(tasks)
        except asyncio.CancelledError:
            for id in ways:  # Before the group cancels them.
                if id in state.items and state.items[id].status == "running":
                    run.publish("item_stopping", id)
            raise
    if ways and state.items.keys().isdisjoint(ways):  # Others have taken all of them meanwhile.
        raise _all_in_use(record.path, [*ways])


def _plugins_for(pipeline: Step, settings: Settings) -> Plugins:
    """Raise `SettingsError` for every mistake that shows without a record."""
    if settings.run.at_once < 1:
        raise SettingsError(f"at_once has to be at least 1, not {settings.run.at_once}")
    _check_arguments(pipeline, settings.pipeline)
    plugins = Plugins(settings)
    for alias, provider in settings.providers.items():
        key_of(provider)
        if ":" not in provider.use:  # Someone's own plug-in may expect that the run has started.
            plugins.get("provider", alias)
    for name in dict.fromkeys((DEFAULT, *settings.sandboxes)):
        plugins.get("sandbox", name)
    return plugins


def secrets_of(plugins: Iterable[Plugins]) -> Secrets:
    """The keys of all their settings."""
    keys = [key_of(provider) for each in plugins for provider in each.settings.providers.values()]
    return Secrets(key for key in (*keys, *(key for each in plugins for key in each.passed.values())) if key)


def _check_same_keys(out: Path, items: Iterable[tuple[Plugins, list[str]]]) -> None:
    """Raise `SettingsError` when these items have different keys. A command has one set of them, for all that it runs,
    so an item would get those of another one."""
    alike: dict[tuple[str, ...], list[str]] = {}
    for plugins, ids in items:
        alike.setdefault(tuple(sorted(secrets_of([plugins]).forms)), []).extend(ids)
    if len(alike) > 1:
        few = min(alike.values(), key=len)
        raise SettingsError(
            f"{', '.join(few)}: with other keys than the rest, and items of one command share them. Go on with each of "
            f"these by itself, such as:\n\n  {to_paste('resume', out, few[0])}"
        )


def _check_input(pipeline: Step, entry: Entry, secrets: Secrets, of: str = "") -> None:
    if unmet := [*needs_of(pipeline).unmet(entry)]:
        raise SettingsError(of + secrets.clean(unmet[0]))
    if entry.path and secrets.are_in_name(pipeline.input or ""):
        raise SettingsError(secrets.clean(f"{of}the name in `input=` of {pipeline.name} holds a key"))


def check_names(items: Iterable[Entry], private: Collection[Path], secrets: Secrets) -> None:
    """Raise `SettingsError` when the name of a file of these items or of an output holds a key, because the history of
    an item refuses such a file, or when two items have the same output."""
    for path in filter(None, (entry.path for entry in items)):
        for name in ("", *_inside(path, private)):
            if secrets.are_in_name(name or path.name):
                raise SettingsError(f"{secrets.clean(str(path / name))} cannot be kept, because its name holds a key")
    outputs: set[str] = set()
    for output in filter(None, (entry.output for entry in items)):
        if secrets.are_in_name(output):
            raise SettingsError(f'no output can have the name "{secrets.clean(output)}", because it holds a key')
        if output.casefold() in outputs:
            raise SettingsError(f'two items have the output "{output}"')
        outputs.add(output.casefold())


def _inside(path: Path, private: Collection[Path]) -> Iterable[str]:
    """What a copy of this input will have in it."""
    return files_and_links(path, without=places_in(path, private))


def _check_space(items: Iterable[Entry], records: Path, private: Collection[Path]) -> None:
    """Raise `SettingsError` when the disk of `records` is too small for a copy of all inputs of these items."""
    size = 0
    for path in filter(None, (entry.path for entry in items)):
        size += path.stat().st_size + sum((path / name).lstat().st_size for name in _inside(path, private))
    if (missing := size - shutil.disk_usage(records).free) > 0:
        raise SettingsError(
            f"the record gets a copy of every input, and its disk has {math.ceil(missing / 1e6)} MB too little for that"
        )


def _check_arguments(pipeline: Step, given: Mapping[str, Any]) -> None:
    if "prompt" in given:
        raise SettingsError("[pipeline]: a prompt belongs to an item; give it with -p or in the input file")
    signature = inspect.signature(pipeline)
    others = [*signature.parameters.values()][1:]
    if not any(other.kind is other.VAR_KEYWORD for other in others):
        names = [other.name for other in others if other.name != "prompt"]
        if unknown := [name for name in given if name not in names]:  # Python's error does not say what would work.
            told = f'[pipeline]: {pipeline.name} takes no "{unknown[0]}"; {instead(unknown[0], names)}'
            raise SettingsError(f"{told} (another pipeline can have its own file: --settings FILE)")
    try:
        signature.bind(None, **given, **({} if needs_of(pipeline).prompt == "refused" else {"prompt": ""}))
    except TypeError as error:
        raise SettingsError(f"[pipeline] does not fit {pipeline.name}: {error}") from error


def _import_file(path: Path) -> Any:
    if not path.is_file():
        raise SettingsError(f"{path}: there is no such file{nearest(path, path.parent.glob('*.py'))}")
    if "." in path.stem:
        raise SettingsError(f"{path}: Python cannot import a file with a dot in its name; rename it")
    module = _import_from(path.resolve().parent, path.stem)
    if Path(module.__file__ or "").resolve() != path.resolve():
        raise SettingsError(f"{path}: Python has another module called {path.stem}; rename the file")
    return module


def _import_module(name: str, folder: Path) -> Any:
    try:
        return _import_from(folder.absolute(), name)
    except ModuleNotFoundError as error:
        if error.name and f"{name}.".startswith(f"{error.name}."):
            raise SettingsError(f"{name}: there is no such module") from error
        raise


def _import_from(folder: Path, name: str) -> Any:
    """Import a module that may be in `folder`, and let it import what lies beside it."""
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
    importlib.invalidate_caches()  # The file may be newer than the last look into its folder.
    return importlib.import_module(name)
