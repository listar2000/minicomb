"""Runs a pipeline over items. The CLI is the public way to do this."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import re
import shlex
import sys
from collections import deque
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

from minicomb.engine.call import Run, unwrapped
from minicomb.engine.events import Event, ItemState, Plan, RunState, fold
from minicomb.engine.item import hash_of, run_item, stop_left_machines
from minicomb.engine.plugins import Plugins, key_of
from minicomb.engine.preflight import check_settings
from minicomb.engine.record import Command, Record, RecordWriter, is_record, is_unused
from minicomb.engine.secrets import Secrets
from minicomb.engine.step import Step
from minicomb.errors import MinicombError, SettingsError, instead, nearest
from minicomb.settings import DEFAULT, Settings
from minicomb.waiting import in_thread


def load_pipeline(reference: str) -> Step:
    """Import the step that `file.py:name` or `package.module:name` names. Raise `SettingsError` if it is not one.

    An error in the pipeline's own code comes through as it is.
    """
    source, colon, name = reference.rpartition(":")
    if reference.endswith(".py"):
        source, name = reference, ""
    elif not colon:
        raise SettingsError(f"{reference}: name the pipeline as file.py:name or package.module:name")
    module = _import_file(Path(source)) if source.endswith(".py") else _import_module(source)
    found = getattr(module, name, None)
    if not isinstance(found, Step):
        steps = [known for known, value in vars(module).items() if isinstance(value, Step)]
        if not name and steps:
            raise SettingsError(f"{source}: say which step, such as {source}:{steps[-1]}; {instead('', steps)}")
        raise SettingsError(f'{source} has no step "{name}"; {instead(name, steps)}')
    return found


async def check_run(
    pipeline: Step,
    items: Path | None,
    settings: Settings,
    out: Path | None = None,
    *,
    only: Collection[str] = (),
    again: Collection[Literal["rejected", "failed"]] = ("failed",),
    redo: Collection[str] = (),
) -> Plan:
    """What `run_pipeline` would do, in a new record if `out` is None. Start nothing, and raise `SettingsError` for what
    it would."""
    folders, plugins = _prepare(pipeline, items, settings, only, out)
    if out is None:
        plan = Plan(list(folders))
    else:
        state, plan = _plan(pipeline, folders, out, only, again, redo)
        _check_saves(state, plan.items, plugins)
    if plan.items:
        await check_settings(plugins)
    return plan


def items_to_run(
    pipeline: Step,
    items: Path | None,
    out: Path,
    *,
    only: Collection[str] = (),
    again: Collection[Literal["rejected", "failed"]] = ("failed",),
    redo: Collection[str] = (),
) -> list[str]:
    """The IDs of the items that `run_pipeline` would run. It takes the same arguments."""
    folders = {id: folder for id, folder in _item_folders(items).items() if not only or id in only}
    return _plan(pipeline, folders, out, only, again, redo)[1].items


def _plan(
    pipeline: Step,
    folders: Mapping[str, Path | None],
    out: Path,
    only: Collection[str],
    again: Collection[Literal["rejected", "failed"]],
    redo: Collection[str],
) -> tuple[RunState, Plan]:
    """The state of the record in `out`, and what to do with the items. Raise `SettingsError` when `out` holds something
    else, for a step in `redo` that no item called, and when others have all the items that are left to run."""
    if not is_record(out) and not is_unused(out):
        raise SettingsError(f"{out} is not empty and holds no record; choose another --out")
    reader = Record(out).follow()
    state = fold(reader.look())
    if state.pipeline not in ("", pipeline.name):
        raise SettingsError(f"{out} is a record of {state.pipeline}, not of {pipeline.name}; choose another --out")
    called = sorted(set().union(*(item.kept.steps for item in state.items.values())))
    if unknown := [name for name in redo if name not in called]:
        raise SettingsError(
            f"no item in {out} has called {', '.join(unknown)}; they called {', '.join(called) or 'none'}"
        )
    plan = Plan(only=[*only])
    for id, folder in folders.items():
        if not _has_to_run(state, id, again, redo):
            if folder and _is_changed(state.items[id], folder):
                plan.changed.append(id)
        elif id in reader.live:
            plan.in_use.append(id)
        else:
            plan.items.append(id)
            if id in state.items and state.items[id].status == "done":
                plan.replaced.append(id)
    if plan.in_use and not plan.items:
        id = plan.in_use[0]
        watch = shlex.join(["minicomb", "watch", str(out), *([id] if not plan.in_use[1:] else [])])
        raise SettingsError(f"{', '.join(plan.in_use)}: in use by another run. To follow that one:\n\n  {watch}")
    # Those that failed go last, because they may do it again, and then no more start.
    plan.items.sort(key=lambda id: id in state.items and state.items[id].status == "failed")
    return state, plan


def _is_changed(item: ItemState, folder: Path) -> bool:
    """Whether an item that has ended started from something else than what is in its folder now."""
    try:
        return item.ended["input"] not in (None, hash_of(folder))
    except MinicombError:  # It could be read then.
        return True


def _check_saves(state: RunState, items: Iterable[str], plugins: Plugins) -> None:
    """Raise `SettingsError` when the sandbox provider cannot read the save of an item that is about to run."""
    use = plugins.settings.sandbox(DEFAULT).use
    for id in items:
        if id not in state.items or not (save := state.items[id].kept.save):
            continue
        if save.machine.use != use or not plugins.get("sandbox", DEFAULT).saves:
            options = "".join(f" and `{name} = {json.dumps(it)}`" for name, it in save.machine.options.items())
            raise SettingsError(
                f"{save.machine.use} has the files of {id}, and sandbox.{DEFAULT} says something else now; go on with "
                f'`use = "{save.machine.use}"`{options}, or choose another --out to start from nothing'
            )


def _has_to_run(
    state: RunState, id: str, again: Collection[Literal["rejected", "failed"]], redo: Collection[str]
) -> bool:
    item = state.items.get(id)
    return not item or not item.ended or item.status in again or not item.kept.steps.isdisjoint(redo)


_ALIKE = 3
"""After so many items in a row that failed for the same reason, no more start. A service may answer nobody any more, or
the pipeline has a bug, and each further item would cost time and money only to fail in the same way."""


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
    command: Command | None = None,
) -> RunState:
    """Run `pipeline` once for each folder in `items` and keep the record in `out`. See docs/record.md for resuming.

    `items` None gives one item named `item` with an empty workspace. The folders in `items` are never changed.
    One item's rejection or failure does not stop the others. When several in a row fail in the same way, no more items
    start, and those that did not are left for the next run. An item that already ended keeps its status, unless
    `again` names that status. `redo` names steps whose saved calls are not reused; an item that called one runs again
    however it ended. `command` is what someone typed to start this, and the record keeps it.

    Several of these can run in one record at the same time. Each leaves alone what another one is working on, and what
    another one has chosen since then. The state that this returns is without those items.

    Raise `SettingsError` before anything starts when `only` or `redo` names something unknown, when `items` has no
    folders, when the settings' `pipeline` table does not fit the pipeline's arguments, when the key of a provider or
    a variable in a `pass_env` is not set, when a provider or the service of a sandbox cannot be made, when the settings
    cannot work together, when `out` holds the record of another pipeline, or when live runs have all the items that are
    left. On cancellation, save the history of each item, stop every sandbox, and tell each service to stop.
    """
    folders, plugins = _prepare(pipeline, items, settings, only, out)
    keys = [key_of(provider) for provider in settings.providers.values()]
    state, plan = await in_thread(_plan, pipeline, folders, out, only, again, redo)
    if plan.items:
        _check_saves(state, plan.items, plugins)
        await check_settings(plugins)
    secrets = Secrets(key for key in (*keys, *plugins.passed.values()) if key)
    record = RecordWriter(out, secrets, state, pipeline.name, settings, command)
    run = Run(settings, plugins, record, on_event)
    try:
        plan = await _queue(run, pipeline, plan, again, redo)
        await _run_items(run, pipeline, {id: folders[id] for id in plan.items})
    except ExceptionGroup as group:
        raise unwrapped(group) from group
    finally:
        record.close()
    return state


async def _queue(
    run: Run,
    pipeline: Step,
    plan: Plan,
    again: Collection[Literal["rejected", "failed"]],
    redo: Collection[str],
) -> Plan:
    """Write into each item that this command is going to run it, and clear it for that. Return what is left of the
    plan, because others may have taken some of the items since it was made. An item with a machine to stop stays
    locked from here on, or another command could take it for that, and then nobody would run it."""
    record = run.record

    def known(id: str) -> tuple[str, int] | None:
        """Who queued an item last, and how often it has started. Another command that ran it has changed one."""
        item = record.state.items.get(id)
        return (item.queued_by, len(item.ran(0))) if item else None

    before = {id: known(id) for id in plan.items}
    await in_thread(record.mend)
    queued = replace(plan, items=[], in_use=[*plan.in_use])
    for id in plan.items:
        item = record.item(id)
        if not await in_thread(item.take) or known(id) != before[id]:
            queued.in_use.append(id)
            item.close()
            continue
        if not queued.items:
            await in_thread(record.begin)
        asked: dict[str, Any] = {"only": plan.only, "again": [*again], "redo": [*redo]}
        run.publish("item_queued", id, by=record.id, pipeline=pipeline.name, **asked)
        # After the event. A run that is killed in between only does it again.
        await in_thread(item.clear, record.about)
        queued.items.append(id)
        if not item.kept.machines:
            item.close()
    queued = replace(queued, replaced=[id for id in plan.replaced if id in queued.items])
    run.publish("items_chosen", **vars(queued))
    return queued


async def _run_items(run: Run, pipeline: Step, folders: Mapping[str, Path | None]) -> None:
    """Run the queued items, and stop the sandboxes that earlier runs left in some items."""
    record, state = run.record, run.record.state
    places = asyncio.Semaphore(run.settings.run.at_once)
    waiting, last = [*folders], deque[str](maxlen=_ALIKE)

    async def stop_left(id: str) -> None:
        item = record.item(id)
        if id in folders:  # `_queue` has kept the lock.
            return await stop_left_machines(run, item)
        try:
            if await in_thread(item.take):
                await stop_left_machines(run, item)
        finally:
            item.close()

    async def take(id: str) -> bool:
        """Take a queued item, unless another command has queued it since."""
        while not await in_thread(record.item(id).take):
            newest = await in_thread(Record(record.path).state, id)
            if newest.items[id].queued_by != record.id:
                return False
            await asyncio.sleep(0.05)  # Another command only looks whether there is something to repair.
        return state.items[id].queued_by == record.id

    async def run_one(id: str) -> None:
        try:
            await run_item(run, id, pipeline, folders[id])
            item = state.items[id]
            # Without its numbers, such as the time until a service answers again.
            last.append(re.sub(r"\d+", "", item.reason or "") if item.status == "failed" else "")
            if waiting and last.count(last[-1]) == _ALIKE and last[-1] and not state.no_more:
                run.publish("no_more_items", error=item.reason)
        finally:
            if state.items[id].status == "running":
                run.publish("item_stopped", id, how="stopped")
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
                if id in stopping or await take(id):
                    tasks.append(group.create_task(run_one(id)))
                else:
                    record.item(id).close()
                    places.release()
                    run.publish("item_left", id=id)
            if tasks:
                await asyncio.wait(tasks)
        except asyncio.CancelledError:
            for id in folders:  # Before the group cancels them.
                if id in state.items and state.items[id].status == "running":
                    run.publish("item_stopping", id)
            raise


def _prepare(
    pipeline: Step, items: Path | None, settings: Settings, only: Collection[str], out: Path | None
) -> tuple[Mapping[str, Path | None], Plugins]:
    """The folder of each item to run, and the plug-ins. Raise `SettingsError` for every mistake that shows without a
    record."""
    folders = _item_folders(items)
    if items and out and out.resolve().is_relative_to(items.resolve()):
        raise SettingsError(f"{out} is in {items}, where every folder is an item; choose another --out")
    if unknown := [id for id in only if id not in folders]:
        where = items or "a run without ITEMS"
        parts = unknown[0].split(",")
        several = len(parts) > 1 and {Path(part).name for part in parts} <= folders.keys()
        meant = "repeat --only for each one" if several else instead(Path(unknown[0]).name, folders)
        raise SettingsError(f'{where} has no item "{unknown[0]}"; {meant}')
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
    return {id: folder for id, folder in folders.items() if not only or id in only}, plugins


def _check_arguments(pipeline: Step, given: Mapping[str, Any]) -> None:
    signature = inspect.signature(pipeline)
    others = [*signature.parameters.values()][1:]
    if not any(other.kind is other.VAR_KEYWORD for other in others):
        names = [other.name for other in others]
        if unknown := [name for name in given if name not in names]:  # Python's error does not say what would work.
            told = f'[pipeline]: {pipeline.name} takes no "{unknown[0]}"; {instead(unknown[0], names)}'
            raise SettingsError(f"{told} (another pipeline can have its own file: --settings FILE)")
    try:
        signature.bind(None, **given)
    except TypeError as error:
        raise SettingsError(f"[pipeline] does not fit {pipeline.name}: {error}") from error


def _item_folders(items: Path | None) -> dict[str, Path | None]:
    if items is None:
        return {"item": None}
    if not items.exists():
        beside = [path for path in items.parent.glob("*") if path.is_dir()]
        raise SettingsError(f"{items}: there is no such folder{nearest(items, beside)}")
    if not items.is_dir():
        raise SettingsError(f"{items} is not a folder of items")
    folders = sorted(path for path in items.iterdir() if path.is_dir() and not path.name.startswith("."))
    if not folders:
        raise SettingsError(
            f"{items} has no folders, and each item is one. If it is an item itself, give the folder around it, and "
            f"--only {items.resolve().name}"
        )
    # Absolute, because a step may change the current folder while other items run.
    return {folder.name: folder.absolute() for folder in folders}


def _import_file(path: Path) -> Any:
    if not path.is_file():
        raise SettingsError(f"{path}: there is no such file{nearest(path, path.parent.glob('*.py'))}")
    if "." in path.stem:
        raise SettingsError(f"{path}: Python cannot import a file with a dot in its name; rename it")
    module = _import_from(path.resolve().parent, path.stem)
    if Path(module.__file__ or "").resolve() != path.resolve():
        raise SettingsError(f"{path}: Python has another module called {path.stem}; rename the file")
    return module


def _import_module(name: str) -> Any:
    try:
        return _import_from(Path.cwd(), name)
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
