"""The command line. See docs/run/cli.md."""

from __future__ import annotations

import asyncio
import functools
import os
import re
import signal
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import replace
from importlib.metadata import version
from pathlib import Path
from types import MappingProxyType
from typing import Any

import click
from rich.text import Text

from minicomb.cli.api_page import describe_found, describe_index, look_up
from minicomb.cli.data import attempt_data, history_data, run_data
from minicomb.cli.display import display
from minicomb.cli.doubts import doubts, doubts_about_models, doubts_about_saves
from minicomb.cli.output import (
    Phase,
    describe_item,
    describe_part,
    describe_pause,
    describe_plan,
    describe_run,
    describe_runs,
    numbered,
    print_all,
    print_bug,
    print_error,
    print_json,
    print_note,
    width_here,
)
from minicomb.cli.providers import add_provider, describe_providers, key_files, load_keys
from minicomb.cli.text import REPOSITORY, path_here
from minicomb.engine.record.events import Event, ItemState, RunState, fold
from minicomb.engine.record.inputs import input_file, read_entries
from minicomb.engine.record.names import RECORDS, find
from minicomb.engine.record.parts import Parts
from minicomb.engine.record.record import Command, Record
from minicomb.engine.record.stages import Stages
from minicomb.engine.run.export import export
from minicomb.engine.run.pause import pause
from minicomb.engine.run.plugins import Plugins
from minicomb.engine.run.preflight import machines_to_try
from minicomb.engine.run.runner import (
    How,
    check_names,
    check_run,
    items_to_resume,
    load_pipeline,
    private_files,
    resume,
    run_pipeline,
    secrets_of,
)
from minicomb.engine.run.step import needs_of
from minicomb.engine.secrets import SECRET
from minicomb.errors import MinicombError, SettingsError, told_by
from minicomb.providers import KINDS
from minicomb.settings import load_settings


def _folder_of_records(_: click.Context, __: click.Parameter, folders: Sequence[str]) -> Path:
    if len(folders) > 1:  # Click would take the last.
        raise SettingsError("--records is there more than once, and a command works in one folder of records")
    folder = folders[0] if folders else str(RECORDS)
    if not folder or folder[0] == "-":  # Click took the next option for it, as after an empty variable of the shell.
        raise SettingsError("--records has no folder after it; one whose name begins with a dash is ./-folder")
    return Path(folder)


_NAME = click.argument("name", required=False)
_RECORDS = click.option(
    "--records",
    metavar="FOLDER",
    multiple=True,
    callback=_folder_of_records,
    help="The folder that has all records, if not records/.",
)
_GRAPH = click.option(
    "--graph", is_flag=True, help="Draw the stages of the pipeline, how its items stand in each and how they moved."
)
_MORE = f"More: {REPOSITORY}/docs/run/cli.md"
_GUIDE = f"{REPOSITORY}/docs/write/pipelines.md"


class _InOrder(click.Group):
    def list_commands(self, ctx: click.Context) -> list[str]:
        """The commands as they stand here. Click would sort them by name."""
        return [*self.commands]


@click.group(cls=_InOrder, epilog=f"To write a pipeline, begin with {_GUIDE}")
@click.version_option(version("minicomb"), message="minicomb %(version)s")
def _cli() -> None:
    """Minicomb runs pipelines in which AI agents do the work and your checks decide what is good enough."""


def main(arguments: Sequence[str]) -> int:
    """Run a command and return its exit code, which docs/run/cli.md explains."""
    try:
        # Not `_cli.main`, which has its own ways with Ctrl-C and with a pipe that nobody reads.
        with _cli.make_context("minicomb", [*arguments] or ["--help"]) as context:
            return _cli.invoke(context)
    except click.exceptions.Exit as ended:  # As after `--help`.
        return ended.exit_code
    except click.UsageError as error:
        print_error(f"{error.format_message()}\n\n  {error.ctx.command_path if error.ctx else 'minicomb'} --help")
        return 2
    except MinicombError as error:
        print_error(told_by(error))
        return 2
    except _BugError as bug:
        print_bug(bug.error)
        return 2
    except BrokenPipeError:  # As of `| head`. Python would fail when it writes the rest at the end.
        nowhere = os.open(os.devnull, os.O_WRONLY)
        for stream in (sys.stdout, sys.stderr):  # With `2>&1`, both go to the same pipe.
            os.dup2(nowhere, stream.fileno())
        return 1
    except OSError as error:
        print_error(f"{error.filename}: {error.strerror}" if error.filename else told_by(error))
        return 2
    except KeyboardInterrupt:
        return 1


# The commands


_AT_ONCE = click.option("--at-once", metavar="N", type=click.IntRange(1), help="Run this many items at the same time.")


@_cli.command("run", epilog=_MORE)
@click.argument("name", metavar="PIPELINE")
@click.argument("paths", metavar="[PATH...]", nargs=-1)
@click.option("-p", "prompts", metavar="PROMPT", multiple=True, help="An item with this prompt. *")
@click.option("-i", "inputs", metavar="FILE", multiple=True, help="Take the items from this input file.")
@click.option("--settings", "file", metavar="FILE", help="Read these settings instead of minicomb.toml.")
@click.option("--set", "changes", metavar="KEY=VALUE", multiple=True, help="Override a setting: run.attempts=5. *")
@_AT_ONCE
@_RECORDS
@click.option("--dry", is_flag=True, help="Check everything and print the input file, start nothing.")
def _run(
    name: str,
    paths: Sequence[str],
    prompts: Sequence[str],
    inputs: Sequence[str],
    file: str | None,
    changes: Sequence[str],
    at_once: int | None,
    records: Path,
    dry: bool,
) -> int:
    """Run a pipeline.

    PIPELINE is a step, as file.py:name or package.module:name. Each PATH is a file or a folder, and one item. So is
    each PROMPT, but one with one PATH are an item together. Without any, the pipeline runs once, on an empty workspace.
    The run and each item get a name of three words, by which the other commands find them.

    \b
    For example:
      minicomb run pictures.py:draw -p "A cat" -p "A fox"
      minicomb run trips.py:day_plan trips/*.json
      minicomb run trips.py:day_plan -i inputs.json

    The exit code is 0 if every item is done, 1 if one is not or you stop the run, and 2 for a mistake in the command
    or the settings. An option with a * can be repeated.
    """
    if len(inputs) > 1:  # Click would take the last.
        raise SettingsError("-i is there more than once, and a run has one input file; put all items into one")
    if any(name.endswith(("/", "/.")) for name in inputs):  # `Path` would forget that.
        raise SettingsError("-i takes a file, and a name with a slash at its end is that of a folder")
    # As after an empty variable of the shell. Before the keys are known, an error says nothing of what was typed.
    if any(re.match(r"--?([a-z]|$)", prompt, re.IGNORECASE) for prompt in prompts):
        raise SettingsError(
            "an option follows -p, so its prompt is missing; one that begins like that goes into a file for -i"
        )
    settings = file or ("minicomb.toml" if Path("minicomb.toml").exists() else None)
    command = _changed(Command(os.getcwd(), name, settings), changes)
    how = _load(command, at_once)
    secrets = secrets_of([Plugins(how.settings)])
    try:
        items = read_entries(prompts, paths, next(map(Path, inputs), None), needs_of(how.pipeline))
    except SettingsError as error:
        raise SettingsError(secrets.clean(str(error))) from None
    # With other settings than usual, nobody reads the `.env` here. It has the keys of the usual ones all the same.
    keys = [*key_files(_settings_of(command).parent), Path(".env").absolute()]
    if dry:
        _until_stopped(check_run(how.pipeline, items, records, how.settings, key_files=keys))
        # Beside the input file, so that that can be saved.
        print_all(*describe_plan(how.pipeline.name, len(items), how.settings), Text(), stderr=True)
        for doubt in _doubts(how):
            print_note(doubt)
        if machines_to_try(Plugins(how.settings)):
            print_all(
                "The run itself tries a container on this computer first, before it pays for anything.", stderr=True
            )
        print_json(secrets.clean(input_file(items)))
        return 0
    check_names(items, private_files(records, keys), secrets)  # Before the notes, which ask services.
    for doubt in _doubts(how):
        print_note(doubt)
    _tell_of_trying([how])
    made: list[Path] = []
    run = functools.partial(
        run_pipeline, how.pipeline, items, records, how.settings, key_files=keys, command=how.command
    )
    return _work(functools.partial(run, on_run=made.append), lambda: Record(made[0]))


@_cli.command("resume", epilog=_MORE)
@_NAME
@click.option("--rejected", is_flag=True, help="Also go on with rejected items.")
@click.option("--redo", metavar="STEP", multiple=True, help="Make this step again, in every item that called it. *")
@click.option("--set", "changes", metavar="KEY=VALUE", multiple=True, help="Override a setting from now on. *")
@_AT_ONCE
@_RECORDS
def _resume(
    name: str | None,
    rejected: bool,
    redo: Sequence[str],
    changes: Sequence[str],
    at_once: int | None,
    records: Path,
) -> int:
    """Go on with a run or an item.

    NAME is that of the run or the item, or the beginning of it. Without one, it is the run that was started last.

    It goes on with each item that is waiting, paused or failed, and makes no finished call again. The pipeline and the
    settings are read again from where the run was started, so you can repair them before.

    \b
    For example:
      minicomb resume
      minicomb resume brave-silver-otter --rejected
      minicomb resume happy-winter --redo draft

    The exit code is 0 if every item that it goes on with is done, 1 if one is not or you stop it, and 2 for a mistake.
    An option with a * can be repeated.
    """
    record, item = _find(records, name)
    events = record.events(item)
    state = fold(events)
    commands = {id: command for id in state.items if (command := record.command(id))}
    if commands.keys() != state.items.keys():
        raise SettingsError(f"{record.path.name} was not started by a command, so nothing says how to go on with it")
    # A project can be moved with its records.
    gone = {each.folder for each in commands.values() if not Path(each.folder).is_dir()}
    commands = {id: replace(each, folder=os.getcwd()) if each.folder in gone else each for id, each in commands.items()}
    if len(folders := sorted({each.folder for each in commands.values()})) > 1:  # Python imports a module only once.
        raise SettingsError(
            f"the items of {record.path.name} belong to different folders, and a command can use the pipeline and the "
            f"settings of only one: {', '.join(folders)}. Go on from the folder where the project is now, or with one "
            "item at a time"
        )
    for folder in sorted(gone):
        print_note(f"{folder} is gone, so the pipeline and the settings are read from {folders[0]}")
    for folder in {_settings_of(command).parent for command in commands.values()}:
        load_keys(folder)  # Also for a sandbox that an item left which does not go on.

    hows: dict[str, How] = {}
    different: list[How] = []
    for command, ids in _alike(commands, items_to_resume(record.path, item, rejected=rejected, redo=redo)):
        how = _load(_changed(command, changes), at_once)
        different.append(how)
        hows |= dict.fromkeys(ids, how)
        for doubt in _doubts(how, {id: state.items[id] for id in ids}):
            print_note(doubt)
    _tell_of_trying(different)
    run = functools.partial(resume, record.path, hows, item, rejected=rejected, redo=redo, seen=state)
    return _work(run, lambda: record, item, events)


@_cli.command("pause", epilog=_MORE)
@_NAME
@_RECORDS
def _pause(name: str | None, records: Path) -> int:
    """Pause a run or an item.

    NAME is that of the run or the item, or the beginning of it. Without one, it is the run that was started last.

    Each item that has not ended is saved, and its sandboxes stop. An agent may be paused in the middle of a reply. The
    items go on when you resume them, as after a crash, and their time limit stands still until then.

    \b
    For example:
      minicomb pause
      minicomb pause happy-winter

    The exit code is 0, 1 if something of this did not work, which a note says, and 2 if there is nothing to pause.
    """
    record, item = _find(records, name)
    _load_keys_of(record, [item] if item else record.ids())
    asked = False

    def on_wait(count: int) -> None:
        nonlocal asked
        if not asked:
            _say(f"Waiting for {count} item{'' if count == 1 else 's'} to stop. A last save can take two minutes.")
        asked = True

    lines, notes = describe_pause(record, _until_stopped(pause(record.path, item, on_wait)))
    print_all(*lines)
    for note in notes:
        print_note(note)
    return 1 if notes else 0


def _load_keys_of(record: Record, ids: Iterable[str]) -> None:
    """The keys of the sandbox providers of these items are where the run found them, or here."""
    folders = [_settings_of(command).parent for id in ids if (command := record.command(id))]
    for folder in dict.fromkeys([*folders, Path()]):
        load_keys(folder)


def _alike(commands: Mapping[str, Command], ids: Iterable[str]) -> Iterable[tuple[Command, list[str]]]:
    """Each different command of these items, and which of them have it."""
    alike: dict[Command, list[str]] = {}
    for id in ids:
        alike.setdefault(commands[id], []).append(id)
    return alike.items()


def _changed(command: Command, changes: Sequence[str]) -> Command:
    """`command` with more changes. Each takes the place of an earlier one for the same key, and an image takes that of
    a build."""
    new = dict(map(_override, changes))
    gone = {*new}
    for key in new:
        table, _, last = key.rpartition(".")
        if table.startswith("sandbox.") and table.count(".") == 1 and last in ("image", "build"):
            gone.add(f"{table}.{'build' if last == 'image' else 'image'}")
    kept = [change for change in command.changes if _override(change)[0] not in gone]
    if lost := next((change for change in kept if SECRET in change), None):
        key = _override(lost)[0]
        raise SettingsError(f"the record has no keys, so it does not know what {key} was; add --set {key}=VALUE")
    return replace(command, changes=(*kept, *(f"{key}={value}" for key, value in new.items())))


class _BugError(Exception):
    """The pipeline's own code broke while it was imported."""

    def __init__(self, error: Exception) -> None:
        self.error = error


def _load(command: Command, at_once: int | None) -> How:
    """The pipeline and the settings that `command` names."""
    file, folder = _settings_of(command), Path(command.folder)
    overrides = dict(map(_override, command.changes)) | ({"run.at_once": str(at_once)} if at_once else {})
    settings = load_settings(file if command.settings or file.exists() else None, overrides, folder)
    load_keys(file.parent)
    try:
        pipeline = load_pipeline(command.pipeline, _seen_from_here(folder))
    except SettingsError:
        raise
    except Exception as error:
        raise _BugError(error) from error
    return How(pipeline, settings, command)


def _settings_of(command: Command) -> Path:
    """The settings file that a command reads, if it is there."""
    return _seen_from_here(Path(command.folder)) / (command.settings or "minicomb.toml")


def _seen_from_here(folder: Path) -> Path:
    """So that a mistake is told with the path that someone typed here."""
    return Path() if folder == Path.cwd() else folder


def _doubts(how: How, items: Mapping[str, ItemState] = MappingProxyType({})) -> list[str]:
    """What is probably a mistake. `items` are those that go on."""
    assert how.command
    overrides = [_override(change)[0] for change in how.command.changes]
    found = doubts(how.pipeline, how.settings, _settings_of(how.command), overrides)
    return found + asyncio.run(doubts_about_models(how.settings)) + doubts_about_saves(how.settings, items)


def _tell_of_trying(hows: Iterable[How]) -> None:
    if any(machines_to_try(Plugins(how.settings)) for how in hows):
        print_all("Trying a container on this computer first. That takes longer when its image has to be made.")


def _work(
    run: Callable[..., Awaitable[RunState]],
    find_record: Callable[[], Record],
    item: str | None = None,
    earlier: Sequence[Event] = (),
) -> int:
    """Call `run`, show how it goes, and return the exit code. With an `item`, it is only about that. From its first
    event on, `find_record` gives what it works in."""
    here = os.getcwd()
    try:
        with display(earlier, name=lambda: find_record().path.name, item=item) as show:
            try:
                state = _follow(run, show)
            finally:
                # A step may have changed it, and what is printed from now on has paths that begin here. No item runs.
                os.chdir(here)  # noqa: TID251
    except _Stopped:
        _finish(find_record(), item)
        return 1
    record = find_record()
    # Not from the record, where other commands may have run some of its items again.
    if item:
        events, taken = _until_taken(record.events(item), state.items[item].queued_by)
        print_all(*describe_item(record, state, Parts(item, events), taken=taken))
    else:
        print_all(*describe_run(record, "ended", state))
    return _exit_code(state)


def _until_taken(events: Sequence[Event], by: str) -> tuple[Sequence[Event], bool]:
    """The events of an item until another command took it after the one that is called `by`, and whether one did."""
    queued = [n for n, event in enumerate(events) if event.kind == "item_queued"]
    mine = next(n for n in queued if events[n].data["by"] == by)
    end = next((n for n in queued if n > mine), None)
    return events[:end], end is not None


def _override(text: str) -> tuple[str, str]:
    key, equals, value = text.partition("=")
    if not key or not equals:
        raise SettingsError(f"--set {text}: write it as KEY=VALUE, such as --set run.attempts=5")
    return key, value


class _Stopped(Exception):
    """A run was stopped before its end, and its record is closed."""


def _follow(run: Callable[..., Awaitable[RunState]], show: Callable[[Event], None]) -> RunState:
    """Call `run`, give its events to `show`, and return what it returns. Raise `_Stopped` when it was stopped before
    its end. If it had not started, that is `KeyboardInterrupt`, and if nobody reads the output any more,
    `BrokenPipeError`.

    Ctrl-C, `kill`, a closed terminal, and a closed pipe such as `| head` stop it. It is cancelled only once, however
    many signals come, because a second time would cut short the stopping of its sandboxes. Only when a pipeline blocks
    the event loop for a second does the next signal interrupt it where it is.
    """
    task: asyncio.Task[None] | None = None
    started = False
    state: RunState | None = None
    asked_at: float | None = None
    unread = False
    still_busy = threading.Timer(2, _say, ["The run has ended, but code in a thread is still running. Ctrl-C ends it."])
    still_busy.daemon = True

    async def wait() -> None:
        nonlocal task, state
        task = asyncio.current_task()
        try:
            state = await run(on_event=on_event)
        finally:
            still_busy.start()  # `asyncio.run` waits for every thread, and nothing can stop one.

    def on_event(event: Event) -> None:
        nonlocal started, unread
        started = True
        try:
            if not unread:
                show(event)
        except OSError:  # It must not reach the pipeline, which would fail with it.
            unread = True
            stop()

    def stop() -> None:
        assert task
        if task.cancelling():
            _say("Still stopping. A sandbox that is left behind costs money.")
        else:
            task.cancel()
            _say("Stopping the sandboxes. The record is kept.")

    def on_signal(*_: object) -> None:
        nonlocal asked_at
        if task is None or task.done():
            raise KeyboardInterrupt  # There is nothing to stop.
        now = time.monotonic()
        if asked_at is None or task.cancelling():
            asked_at = now
            task.get_loop().call_soon_threadsafe(stop)
        elif now - asked_at >= 1:  # The pipeline's own code blocks the event loop, so `stop` has not run.
            asked_at = now
            raise KeyboardInterrupt

    signals = [signal.SIGINT, signal.SIGTERM, signal.SIGHUP]
    # `nohup` makes Python ignore one of them, and then it stays so.
    before = {number: signal.getsignal(number) for number in signals if signal.getsignal(number) != signal.SIG_IGN}
    try:
        for number in before:
            signal.signal(number, on_signal)
        asyncio.run(wait())
    except (asyncio.CancelledError, KeyboardInterrupt):
        if unread:
            raise BrokenPipeError from None
        if not state:
            raise (_Stopped if started else KeyboardInterrupt) from None
    finally:
        still_busy.cancel()
        for number, handler in before.items():
            signal.signal(number, handler)
    assert state
    return state


def _until_stopped[T](work: Coroutine[Any, Any, T]) -> T:
    """As `asyncio.run`, but `kill` and a closed terminal cancel `work` as Ctrl-C does, so that it stops what it
    started. However many signals come, it is not interrupted in that."""

    async def wait() -> T:
        task = asyncio.current_task()
        assert task
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            asyncio.get_running_loop().add_signal_handler(number, task.cancel)
        return await work

    try:
        return asyncio.run(wait())
    except asyncio.CancelledError:
        raise KeyboardInterrupt from None


def _say(text: str) -> None:
    with suppress(OSError):  # There may be nobody left to tell.
        print(text, file=sys.stderr)


def _find(records: Path, name: str | None, *, graph: bool = False) -> tuple[Record, str | None]:
    """The run that has this name, or the item and its run. Without a name, it is the last run."""
    run, item = find(records, name)
    if graph and item:
        raise SettingsError(f"--graph draws a whole run, and {item} is an item")
    return Record(run), item


@_cli.command("show", epilog=_MORE)
@_NAME
@click.argument("attempt", required=False)
@click.option("--follow", is_flag=True, help="Keep up with a run or an item until it ends.")
@click.option("--all", "every", is_flag=True, help="List all runs.")
@_GRAPH
@_RECORDS
@click.option("--json", "as_json", is_flag=True, help="Print all of it as JSON, for a program.")
def _show(
    name: str | None, attempt: str | None, follow: bool, every: bool, graph: bool, records: Path, as_json: bool
) -> int:
    """See how a run, an item or an attempt went.

    NAME is that of the run or the item, or the beginning of it. Without one, it is the run that was started last.

    With an item, you see each of its attempts, what stopped it, what it returned and where its files are. With an
    ATTEMPT, which is a number on the page of the item, you see what the agent did and what the checks found, or how the
    trials of a solver ended and where their files are.

    With --follow, it works from another terminal until the run or the item ends. Of an item, you see what its agents
    do. Ctrl-C stops only the page.

    \b
    For example:
      minicomb show
      minicomb show --all
      minicomb show brave-silver-otter --follow
      minicomb show brave-silver-otter --graph
      minicomb show happy-winter
      minicomb show happy-winter 2
      minicomb show --json

    The exit code is 0, or 2 if there is no such run, item or attempt. With --follow, it is 1 if an item is not done.
    """
    if every:
        if name or follow or graph or as_json:
            raise SettingsError("--all lists the runs, and goes only with --records")
        print_all(*describe_runs(records))
        return 0
    if follow and (attempt or as_json):
        raise SettingsError(f"--follow draws the page of a run or an item, and goes without {attempt or '--json'}")
    record, item = _find(records, name, graph=graph)
    if attempt and not item:
        raise SettingsError(f"{record.path.name} is a run, and only an item has attempts")
    if follow:
        return _follow_to_the_end(record, item, graph)
    phase, events, state = _read(record, item)
    history = Parts(item, events) if item else None
    if as_json:
        now = time.time()
        if history and attempt:
            data = attempt_data(record, history, numbered(history, attempt))
        elif history:
            data = history_data(record, state.items[history.id], history, now)
        else:
            data = run_data(record, phase, state, Stages(events), now)
        print_json(data)
    elif history and attempt:
        print_all(*describe_part(record, state, history, attempt))
    elif history:
        print_all(*describe_item(record, state, history))
    else:
        print_all(*describe_run(record, phase, state, Stages(events) if graph else None))
    return 0


def _follow_to_the_end(record: Record, item: str | None, graph: bool) -> int:
    """Show how a run or an item goes on in another command, and then how it went. Return its exit code."""
    reader = record.follow(item)
    events = reader.look()
    state = fold(events)

    if reader.goes_on(state):
        try:
            with display(events[:-1], name=lambda: record.path.name, item=item, graph=graph) as show:
                show(events[-1])  # It makes it draw what there is.
                new: list[Event] = []
                while True:
                    started = time.monotonic()
                    for event in new:
                        show(event)
                        state.apply(event)
                    if not reader.goes_on(state):
                        break
                    # Looking at many items takes a while, so rest longer after that.
                    time.sleep(max(0.2, 4 * (time.monotonic() - started)))
                    new = reader.look()
        except KeyboardInterrupt:
            _say("The run goes on.")
            raise
    return _finish(record, item, graph=graph)


@_cli.command("export", options_metavar="--to FOLDER [OPTIONS]", epilog=_MORE)
@_NAME
@click.option("--to", metavar="FOLDER", type=Path, required=True, help="Where each item gets a folder of its own.")
@click.option("--version", metavar="VERSION", help="Copy all files that the item had at this version instead.")
@_RECORDS
def _export(name: str | None, to: Path, version: str | None, records: Path) -> int:
    """Copy the output of a run or an item to a folder.

    NAME is that of the run or the item, or the beginning of it. Without one, it is the run that was started last.

    Every item that is done gets a folder in FOLDER, with the name that the input file gives its output, or its own.
    Nothing that is there already is changed. If one of the folders is there, nothing is copied.

    VERSION is an ID on the page of the item, or the beginning of it. If the sandbox provider keeps the files, a sandbox
    starts for this and is stopped afterwards.

    \b
    For example:
      minicomb export --to guides
      minicomb export brave-silver-otter --to guides
      minicomb export happy-winter --version 3f2a91c --to before

    The exit code is 0, or 2 if there is nothing to copy, a folder is there already, or the files of a version are gone.
    """
    record, item = _find(records, name)
    if item and version is not None:
        _load_keys_of(record, [item])
    done = _until_stopped(export(record, to, item, version))
    if item:
        what = f"The output of {item} is" if version is None else f"The files of {item} are"
        print_all(f"{what} in {path_here(done.folders[item])}/")
    else:
        count = len(done.folders)
        what, are = ("outputs", "are") if count > 1 else ("output", "is")
        print_all(f"{count} {what} of {record.path.name} {are} in {path_here(to)}/, each in a folder of its own.")
    for status, count in done.without.items():
        print_all(f"{count} {status} {'items have' if count > 1 else 'item has'} none.")
    for sandbox in done.left:
        print_note(f"the sandbox {sandbox} could not be stopped; it stops by itself within an hour")
    return 0


@_cli.command("api", epilog=f"To learn how to write a pipeline: {_GUIDE}")
@click.argument("name", required=False)
def _api(name: str | None) -> int:
    """Look up what a pipeline can use.

    Without a NAME, it lists every call. With one, it shows what the call takes, does and costs. A NAME is what you
    write in a pipeline, or only its last part.

    \b
    For example:
      minicomb api
      minicomb api ws.copy
      minicomb api Rubric

    The exit code is 0, or 2 if there is no such name.
    """
    print_all(*(describe_found(look_up(name), width_here()) if name else describe_index(width_here())))
    return 0


@_cli.group("providers", invoke_without_command=True, epilog=_MORE)
@click.pass_context
def _providers(context: click.Context) -> int:
    """See or add the services that have the models.

    Without a command, it shows the providers that every run on this machine can use, and whether their keys are there.

    \b
    For example:
      minicomb providers
      minicomb providers add vercel
      minicomb providers add proxy --url https://plans.example.com/v1
    """
    if not context.invoked_subcommand:
        print_all(*describe_providers(width_here()))
    return 0


@_providers.command("add", epilog=_MORE)
@click.argument("name")
@click.option("--url", metavar="URL", help="The address of an API like OpenAI's, such as https://plans.example.com/v1.")
@click.option("--region", metavar="REGION", help="The AWS region, for bedrock.")
@click.option("--use", metavar="KIND", help=f"One of {', '.join(KINDS)}, if the name does not say it.")
def _add_provider(name: str, **given: str | None) -> int:
    """Register a provider, or give it another key.

    NAME is what you will write in front of its models, such as proxy. For a service that minicomb knows, such as
    vercel, a key is enough. You are asked for it, and it is not shown. A program can write it to the standard input.
    """
    print_all(*add_provider(name, {name: value for name, value in given.items() if value}))
    return 0


def _read(record: Record, item: str | None = None) -> tuple[Phase, list[Event], RunState]:
    """How a run or an item stands, its events, and the state after them."""
    reader = record.follow(item)
    events = reader.look_twice()
    state = fold(events)
    if reader.goes_on(state):
        return "live", events, state
    return "died" if any(each.died for each in state.items.values()) else "ended", events, state


def _finish(record: Record, item: str | None = None, *, graph: bool = False) -> int:
    """Show how a run or an item went, and return its exit code."""
    phase, events, state = _read(record, item)
    if item:
        print_all(*describe_item(record, state, Parts(item, events)))
    else:
        print_all(*describe_run(record, phase, state, Stages(events) if graph else None))
    return _exit_code(state)


def _exit_code(state: RunState) -> int:
    """A command counts the items that it took, without those that another one has."""
    ids = state.items.keys() & state.plan.items if state.plan else state.items
    return 0 if all(state.items[id].status == "done" for id in ids) else 1


def entry() -> None:
    code = main(sys.argv[1:])
    if any(thread.name.startswith("asyncio_") for thread in threading.enumerate()):
        sys.stdout.flush()
        os._exit(code)  # Code hangs in a thread. Python cannot stop it, and would wait for it for ever.
    sys.exit(code)
