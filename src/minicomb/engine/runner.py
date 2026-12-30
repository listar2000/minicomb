"""Runs a pipeline over items. The CLI is the public way to do this."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import sys
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import Any, Literal

from minicomb.engine.call import Run, unwrapped
from minicomb.engine.events import Event, Plan, RunState
from minicomb.engine.item import hash_of, run_item, stop_left_machines
from minicomb.engine.plugins import Plugins, key_of
from minicomb.engine.preflight import check_settings
from minicomb.engine.record import Command, ItemWriter, Record, RecordWriter
from minicomb.engine.secrets import Secrets
from minicomb.engine.starts import Starts
from minicomb.engine.step import Step
from minicomb.engine.waiting import in_thread
from minicomb.errors import MinicombError, SettingsError, instead, nearest
from minicomb.settings import DEFAULT, Settings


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
        record = RecordWriter(out, Secrets(()))
        record.check(pipeline.name)
        plan = _plan(record, folders, again, _items_that_called(redo, out))
        _check_saves(record, plan.items, settings)
    if plan.items:
        await check_settings(plugins)
    return plan


def items_to_run(
    items: Path | None,
    out: Path,
    *,
    only: Collection[str] = (),
    again: Collection[Literal["rejected", "failed"]] = ("failed",),
    redo: Collection[str] = (),
) -> list[str]:
    """The IDs of the items that `run_pipeline` would run. It takes the same arguments."""
    record = RecordWriter(out, Secrets(()))
    redone = _items_that_called(redo, out)
    chosen = [id for id in _item_folders(items) if not only or id in only]
    return [id for id in chosen if _has_to_run(record.item(id), again, redone)]


def _plan(
    record: RecordWriter,
    folders: Mapping[str, Path | None],
    again: Collection[Literal["rejected", "failed"]],
    redone: Collection[str],
) -> Plan:
    plan = Plan()
    for id, folder in folders.items():
        item = record.item(id)
        if _has_to_run(item, again, redone):
            plan.items.append(id)
        elif folder and _is_changed(item, folder):
            plan.changed.append(id)
    return plan


def _is_changed(item: ItemWriter, folder: Path) -> bool:
    """Whether an item that has ended started from something else than what is in its folder now."""
    try:
        return item.input() not in (None, hash_of(folder))
    except MinicombError:  # It could be read then.
        return True


def _check_saves(record: RecordWriter, items: Iterable[str], settings: Settings) -> None:
    """Raise `SettingsError` when another sandbox provider has the files of an item that is about to run."""
    use = settings.sandbox(DEFAULT).use
    for id in items:
        if (save := record.item(id).save) and save.machine.use != use:
            raise SettingsError(
                f"{save.machine.use} has the files of {id}, and sandbox.{DEFAULT} says `{use}` now; go on with "
                f'`use = "{save.machine.use}"`, or choose another --out to start from nothing'
            )


def _has_to_run(item: ItemWriter, again: Collection[Literal["rejected", "failed"]], redone: Collection[str]) -> bool:
    status = item.status()
    return status is None or status in again or item.id in redone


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
    One item's rejection or failure does not stop the others. When a provider answers nobody any more, no more items
    start, and those that did not are left for the next run. An item that already ended keeps its status, unless
    `again` names that status. `redo` names steps whose saved calls are not reused; an item that called one runs again
    however it ended. `command` is what someone typed to start this, and the record keeps it.

    Raise `SettingsError` before anything starts when `only` or `redo` names something unknown, when `items` has no
    folders, when the settings' `pipeline` table does not fit the pipeline's arguments, when the key of a provider or
    a variable in a `pass_env` is not set, when a provider or the service of a sandbox cannot be made, when the settings
    cannot work together, or when `out` holds the record of another pipeline or belongs to a live run.
    On cancellation, save the history of each item, stop every sandbox, tell the trial runner to stop, and end the
    record.
    """
    folders, plugins = _prepare(pipeline, items, settings, only, out)
    redone = await in_thread(_items_that_called, redo, out)
    keys = [key_of(provider) for provider in settings.providers.values()]
    record = RecordWriter(out, Secrets(key for key in (*keys, *plugins.passed.values()) if key))
    if chosen := await in_thread(partial(items_to_run, items, out, only=only, again=again, redo=redo)):
        _check_saves(RecordWriter(out, Secrets(())), chosen, settings)
        await check_settings(plugins)
    run = Run(settings, plugins, record, on_event)
    at_once = asyncio.Semaphore(settings.run.at_once)

    def make_ready() -> Plan:
        """What to run, after forgetting what it should not reuse."""
        plan = _plan(record, folders, again, redone)
        for id in plan.items:
            item = record.item(id)
            item.restart(forgive=item.status() == "rejected" and "rejected" in again, redo=redo)
        return plan

    async def run_items(chosen: Sequence[str]) -> None:
        starts = Starts(run, len(chosen))

        async def run_one(id: str) -> None:
            async with at_once:
                if await starts.another():
                    await run_item(run, id, pipeline, folders[id], starts)

        async with asyncio.TaskGroup() as group:
            left = Record(record.path).machines()
            tasks = [group.create_task(stop_left_machines(run, record.item(id))) for id in left]
            tasks += [group.create_task(run_one(id)) for id in chosen]
            try:
                if tasks:
                    await asyncio.wait(tasks)
            except asyncio.CancelledError:
                run.publish("run_stopping")  # Before the group cancels the items.
                raise

    try:
        await in_thread(record.open, pipeline.name)
        await in_thread(record.describe, pipeline.name, settings, folders, command)
        plan = await in_thread(make_ready)
        run.publish("run_started", pipeline=pipeline.name, items=plan.items, only=list(only), changed=plan.changed)
        try:
            await run_items(plan.items)
        except ExceptionGroup as group:
            raise unwrapped(group) from group
        finally:
            run.publish("run_ended")
    finally:
        record.close()
    return record.state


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
            raise SettingsError(f'[pipeline]: {pipeline.name} takes no "{unknown[0]}"; {instead(unknown[0], names)}')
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


def _items_that_called(steps: Collection[str], out: Path) -> set[str]:
    """The items in the record that called one of `steps`. Raise `SettingsError` for a step that none called."""
    if not steps:
        return set()
    called: dict[str, set[str]] = {}
    for event in Record(out).events():
        if event.kind == "step_started" and event.step and event.item:
            name = event.step.rpartition("/")[2].partition("#")[0]
            called.setdefault(name, set()).add(event.item)
    if unknown := [name for name in steps if name not in called]:
        raise SettingsError(
            f"no item in {out} has called {', '.join(unknown)}; they called {', '.join(called) or 'none'}"
        )
    return set().union(*(called[name] for name in steps))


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
