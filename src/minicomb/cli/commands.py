"""The command line. See docs/cli.md."""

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
    describe_plan,
    describe_run,
    numbered,
    print_all,
    print_bug,
    print_error,
    print_json,
    print_note,
    width_here,
)
from minicomb.cli.providers import add_provider, describe_providers, load_keys
from minicomb.cli.text import REPOSITORY, as_argument, path_here
from minicomb.engine.events import Event, ItemState, RunState, fold
from minicomb.engine.export import export
from minicomb.engine.inputs import input_file, read_entries
from minicomb.engine.parts import Parts
from minicomb.engine.plugins import Plugins
from minicomb.engine.preflight import machines_to_try
from minicomb.engine.record import Command, Record, check_unused, is_record, open_record
from minicomb.engine.runner import (
    How,
    check_names,
    check_run,
    items_to_resume,
    load_pipeline,
    resume,
    run_pipeline,
    secrets_of,
)
from minicomb.engine.secrets import SECRET
from minicomb.engine.stages import Stages
from minicomb.engine.step import needs_of
from minicomb.errors import MinicombError, SettingsError, told_by
from minicomb.settings import load_settings

_RECORD = click.argument("record", type=Path)
_ITEM = click.argument("item", required=False)
_GRAPH = click.option(
    "--graph", is_flag=True, help="Draw the stages of the pipeline, how its items stand in each and how they moved."
)
_DOCS = f"{REPOSITORY}/docs"
_MORE = f"More: {_DOCS}/cli.md"


class _InOrder(click.Group):
    def list_commands(self, ctx: click.Context) -> list[str]:
        """The commands as they stand here. Click would sort them by name."""
        return [*self.commands]


@click.group(cls=_InOrder, epilog=f"To write a pipeline, begin with {_DOCS}/pipelines.md")
@click.version_option(version("minicomb"), message="minicomb %(version)s")
def _cli() -> None:
    """Minicomb runs pipelines in which AI agents do the work and your checks decide what is good enough."""


def main(arguments: Sequence[str]) -> int:
    """Run a command and return its exit code, which docs/cli.md explains."""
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


@_cli.command("run", options_metavar="--out RECORD [OPTIONS]", epilog=_MORE)
@click.argument("name", metavar="PIPELINE")
@click.argument("paths", metavar="[PATH...]", nargs=-1)
@click.option("-p", "prompts", metavar="PROMPT", multiple=True, help="An item with this prompt. *")
@click.option("-i", "inputs", metavar="FILE", multiple=True, help="Take the items from this input file.")
@click.option("--out", metavar="RECORD", type=Path, help="A new folder that keeps everything the run does.")
@click.option("--settings", "file", metavar="FILE", help="Read these settings instead of minicomb.toml.")
@click.option("--set", "changes", metavar="KEY=VALUE", multiple=True, help="Override a setting: run.attempts=5. *")
@_AT_ONCE
@click.option("--dry", is_flag=True, help="Check everything and print the input file, start nothing.")
def _run(
    name: str,
    paths: Sequence[str],
    prompts: Sequence[str],
    inputs: Sequence[str],
    out: Path | None,
    file: str | None,
    changes: Sequence[str],
    at_once: int | None,
    dry: bool,
) -> int:
    """Run a pipeline.

    PIPELINE is a step, as file.py:name or package.module:name. Each PATH is a file or a folder, and one item. So is
    each PROMPT, but one with one PATH are an item together. Without any, the pipeline runs once, on an empty workspace.

    \b
    For example:
      minicomb run pictures.py:draw -p "A cat" -p "A fox" --out runs/june
      minicomb run trips.py:day_plan trips/*.json --out runs/june
      minicomb run trips.py:day_plan -i inputs.json --out runs/june

    The exit code is 0 if every item is done, 1 if one is not or you stop the run, and 2 for a mistake in the command
    or the settings. An option with a * can be repeated.
    """
    if not out and not dry:
        raise SettingsError("--out RECORD is missing. It names the folder that keeps the run, such as --out runs/june.")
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
    if dry:
        _until_stopped(check_run(how.pipeline, items, how.settings, out))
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
    assert out
    check_unused(out)  # These two before the notes, which ask services.
    check_names(items, secrets)
    for doubt in _doubts(how):
        print_note(doubt)
    _tell_of_trying([how])
    run = functools.partial(run_pipeline, how.pipeline, items, out, how.settings, command=how.command)
    return _work(run, Record(out.absolute()))  # A step may change the current folder.


@_cli.command("resume", epilog=_MORE)
@_RECORD
@_ITEM
@click.option("--rejected", is_flag=True, help="Also go on with rejected items.")
@click.option("--redo", metavar="STEP", multiple=True, help="Make this step again, in every item that called it. *")
@click.option("--set", "changes", metavar="KEY=VALUE", multiple=True, help="Override a setting from now on. *")
@_AT_ONCE
def _resume(
    record: Path, item: str | None, rejected: bool, redo: Sequence[str], changes: Sequence[str], at_once: int | None
) -> int:
    """Go on with a run or an item.

    It goes on with each item that was stopped or failed, and makes no finished call again. The pipeline and the
    settings are read again from where the run was started, so you can repair them before.

    \b
    For example:
      minicomb resume runs/june
      minicomb resume runs/june heron
      minicomb resume runs/june --rejected
      minicomb resume runs/june heron --redo draft

    The exit code is 0 if every item that it goes on with is done, 1 if one is not or you stop it, and 2 for a mistake.
    An option with a * can be repeated.
    """
    opened, item = _open("resume", record, item), item and _id(item)
    events = opened.events(item)
    state = fold(events)
    commands = {id: command for id in state.items if (command := opened.command(id))}
    if commands.keys() != state.items.keys():
        raise SettingsError(f"{record} was not started from the command line, so nothing says how to go on with it")
    # A project can be moved with its records.
    gone = {each.folder for each in commands.values() if not Path(each.folder).is_dir()}
    commands = {id: replace(each, folder=os.getcwd()) if each.folder in gone else each for id, each in commands.items()}
    if len(folders := sorted({each.folder for each in commands.values()})) > 1:  # Python imports a module only once.
        raise SettingsError(
            f"the items of {record} belong to different folders, and a command can use the pipeline and the settings "
            f"of only one: {', '.join(folders)}. Go on from the folder where the project is now, or with one item at a "
            "time"
        )
    for folder in sorted(gone):
        print_note(f"{folder} is gone, so the pipeline and the settings are read from {folders[0]}")
    for folder in {_settings_of(command).parent for command in commands.values()}:
        load_keys(folder)  # Also for a sandbox that an item left which does not go on.

    hows: dict[str, How] = {}
    different: list[How] = []
    for command, ids in _alike(commands, items_to_resume(record, item, rejected=rejected, redo=redo)):
        how = _load(_changed(command, changes), at_once)
        different.append(how)
        hows |= dict.fromkeys(ids, how)
        for doubt in _doubts(how, {id: state.items[id] for id in ids}):
            print_note(doubt)
    _tell_of_trying(different)
    run = functools.partial(resume, record, hows, item, rejected=rejected, redo=redo, seen=state)
    return _work(run, Record(record.absolute()), item, events)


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
    run: Callable[..., Awaitable[RunState]], record: Record, item: str | None = None, earlier: Sequence[Event] = ()
) -> int:
    """Call `run`, show how it goes, and return the exit code. With an `item`, it is only about that."""
    try:
        with display(earlier, name=path_here(record.path), item=item) as show:
            state = _follow(run, show)
    except _Stopped:
        _finish(record, item)
        return 1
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


def _id(typed: str) -> str:
    """The item that was meant, also when the shell completed the name of its folder."""
    path = Path(typed)
    return path.name if path.name and (len(path.parts) == 1 or path.is_dir()) else typed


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


def _open(command: str, named: Path, *of_it: str | None, graph: bool = False) -> Record:
    """The record that was named, and perhaps an item and an attempt of it. For an item in the record's place, raise an
    error with the command that was probably meant."""
    given = [each for each in of_it if each]
    if graph and given:
        raise SettingsError("--graph draws a whole run, so it takes no item")
    path = Path(os.path.abspath(named))  # Without `..`, because a folder around it may be a record.
    if is_record(path):
        return Record(named)
    if given and is_record(Path(given[0])):
        record, rest = Path(given[0]), [path.name, *given[1:]]
    elif around := next((folder for folder in path.parents if is_record(folder)), None):
        record, rest = around, [*path.relative_to(around).parts[1:2], *given]  # items/heron
    else:
        return open_record(named)  # It says what there is.
    if command == "watch":
        rest = rest[:1]  # It has no attempts.
    meant = " ".join(["minicomb", command, path_here(record), *map(as_argument, rest)])
    raise SettingsError(f"{named} is not a record. Did you mean this?\n\n  {meant}")


@_cli.command("watch", epilog=_MORE)
@_RECORD
@_ITEM
@_GRAPH
def _watch(record: Path, item: str | None, graph: bool) -> int:
    """Follow a run or an item as it goes.

    It works from another terminal, until the run ends. With an ITEM, you see what its agents do. Ctrl-C stops the
    watching, not the run.

    \b
    For example:
      minicomb watch runs/june
      minicomb watch runs/june --graph
      minicomb watch runs/june heron

    The exit code is that of the run. With an ITEM, it is 0 if that is done and 1 if not.
    """
    opened, item = _open("watch", record, item, graph=graph), item and _id(item)
    reader = opened.follow(item)
    events = reader.look()
    state = fold(events)
    if item:
        opened.item(item, state)  # Raises an error for an unknown one.

    if reader.goes_on(state):
        try:
            with display(events[:-1], name=path_here(opened.path), item=item, graph=graph) as show:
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
    return _finish(opened, item, graph=graph)


@_cli.command("show", epilog=_MORE)
@_RECORD
@_ITEM
@click.argument("attempt", required=False)
@_GRAPH
@click.option("--json", "as_json", is_flag=True, help="Print all of it as JSON, for a program.")
def _show(record: Path, item: str | None, attempt: str | None, graph: bool, as_json: bool) -> int:
    """See how a run, an item or an attempt went.

    With an ITEM, you see each of its attempts, what stopped it, what it returned and where its files are. With an
    ATTEMPT, which is a number on the page of the item, you see what the agent did and what the checks found, or how the
    trials of a solver ended and where their files are.

    \b
    For example:
      minicomb show runs/june
      minicomb show runs/june --graph
      minicomb show runs/june heron
      minicomb show runs/june heron 2
      minicomb show runs/june --json

    The exit code is 0, or 2 if there is no such record, item or attempt.
    """
    opened, item = _open("show", record, item, attempt, graph=graph), item and _id(item)
    phase, events, state = _read(opened, item)
    if item:
        opened.item(item, state)  # Raises an error for an unknown one.
    history = Parts(item, events) if item else None
    if as_json:
        now = time.time()
        if history and attempt:
            data = attempt_data(opened, history, numbered(history, attempt))
        elif history:
            data = history_data(opened, state.items[history.id], history, now)
        else:
            data = run_data(opened, phase, state, Stages(events), now)
        print_json(data)
    elif history and attempt:
        print_all(*describe_part(opened, state, history, attempt))
    elif history:
        print_all(*describe_item(opened, state, history))
    else:
        print_all(*describe_run(opened, phase, state, Stages(events) if graph else None))
    return 0


@_cli.command("export", options_metavar="--to FOLDER [OPTIONS]", epilog=_MORE)
@_RECORD
@_ITEM
@click.option("--to", metavar="FOLDER", type=Path, required=True, help="Where each item gets a folder of its own.")
@click.option("--version", metavar="VERSION", help="Copy all files that the ITEM had at this version instead.")
def _export(record: Path, item: str | None, to: Path, version: str | None) -> int:
    """Copy the output of a run or an item to a folder.

    Every item that is done gets a folder in FOLDER, with the name that the input file gives its output, or its ID.
    Nothing that is there already is changed. If one of the folders is there, nothing is copied.

    VERSION is an ID on the page of the ITEM, or the beginning of it. If the sandbox provider keeps the files, a sandbox
    starts for this and is stopped afterwards.

    \b
    For example:
      minicomb export runs/june --to guides
      minicomb export runs/june heron --to guides
      minicomb export runs/june heron --version 3f2a91c --to before

    The exit code is 0, or 2 if there is nothing to copy, a folder is there already, or the files of a version are gone.
    """
    opened, item = _open("export", record, item), item and _id(item)
    if version is not None:
        if not item:
            raise SettingsError("--version goes with an ITEM, because each version belongs to one")
        opened.item(item)  # Raises an error for an unknown one.
        if begun := opened.command(item):  # The key of the sandbox provider is where the run found it.
            load_keys(_settings_of(begun).parent)
        load_keys(Path())
    done = _until_stopped(export(opened, to, item, version))
    if item:
        what = f"The output of {item} is" if version is None else f"The files of {item} are"
        print_all(f"{what} in {path_here(done.folders[item])}/")
    else:
        count = len(done.folders)
        what = f"{count} outputs are" if count > 1 else "1 output is"
        print_all(f"{what} in {path_here(to)}/, each in a folder of its own.")
    for status, count in done.without.items():
        print_all(f"{count} {status} {'items have' if count > 1 else 'item has'} none.")
    for sandbox in done.left:
        print_note(f"the sandbox {sandbox} could not be stopped; it stops by itself within an hour")
    return 0


@_cli.command("api", epilog=f"To learn how to write a pipeline: {_DOCS}/pipelines.md")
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
@click.option("--use", metavar="KIND", help="vercel, bedrock or proxy, if the name does not say it.")
def _add_provider(name: str, **given: str | None) -> int:
    """Register a provider, or give it another key.

    NAME is what you will write in front of its models, such as proxy. For vercel and bedrock, a key is enough. You are
    asked for it, and it is not shown. A program can write it to the standard input.
    """
    print_all(*add_provider(name, {name: value for name, value in given.items() if value}))
    return 0


def _read(record: Record, item: str | None = None) -> tuple[Phase, list[Event], RunState]:
    """How a run or an item stands, its events, and the state after them."""
    reader = record.follow(item)
    events = reader.look()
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
