"""The command line. See docs/cli.md."""

from __future__ import annotations

import argparse
import asyncio
import functools
import os
import re
import signal
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from importlib.metadata import version
from pathlib import Path

from rich.text import Text

from minicomb.cli.data import attempt_data, history_data, run_data
from minicomb.cli.display import display
from minicomb.cli.doubts import doubts, doubts_about_models, doubts_about_saves
from minicomb.cli.output import (
    Phase,
    asked_for,
    describe_item,
    describe_part,
    describe_plan,
    describe_resumed,
    describe_run,
    numbered,
    print_all,
    print_bug,
    print_error,
    print_json,
    print_note,
    to_resume,
    width_here,
)
from minicomb.cli.providers import add_provider, describe_providers, load_keys
from minicomb.cli.text import READABLE, as_argument, in_columns, path_here, typed
from minicomb.engine.events import Event, RunState, fold
from minicomb.engine.fetch import fetch
from minicomb.engine.parts import Parts
from minicomb.engine.record import Command, Record, is_record, open_record
from minicomb.engine.runner import check_run, items_to_run, load_pipeline, run_pipeline
from minicomb.engine.stages import Stages
from minicomb.errors import MinicombError, SettingsError, closest, instead
from minicomb.settings import SOURCE, load_settings


@dataclass(frozen=True)
class _Command:
    """What a command takes. Its help and its parser are both made from this."""

    usage: str
    summary: str
    about: str
    arguments: dict[str, str]
    """What each one is, in their order."""
    needed: int = 1
    """How many of them have to be there."""
    options: dict[str, str] = field(default_factory=dict)
    """What each one does, by its flag and the name of its value, if it takes one."""
    repeated: tuple[str, ...] = ()
    """The flags that can be given more than once."""
    exit_code: str = ""
    examples: tuple[str, ...] = ()


_DOCS = f"https://github.com/listar2000/minicomb/blob/{SOURCE}/docs"
_RECORD = "the folder that --out named"
_ITEM = "an item's ID, which is the name of its folder"
_GRAPH = "draw the stages of the pipeline, with how its items stand in each and how they moved"

_COMMANDS = {
    "run": _Command(
        usage="run PIPELINE [ITEMS] --out RECORD",
        summary="run a pipeline, or resume a run",
        about="Run a pipeline for each item. Running the same command again resumes the run.",
        arguments={
            "PIPELINE": "a step, as file.py:name or package.module:name",
            "ITEMS": "a folder with a folder for each item; without it, the pipeline runs once, on an empty workspace",
        },
        options={
            "--out RECORD": "the folder that keeps everything the run does",
            "--settings FILE": "read these settings instead of minicomb.toml",
            "--set KEY=VALUE": "override a setting, such as run.attempts=5",
            "--at-once N": "run this many items at the same time",
            "--only ID": "run only this item",
            "--again rejected": "also run rejected items; failed ones always run again",
            "--redo STEP": "make this step again, in every item that called it",
            "--dry": "check and print the settings and items, start nothing",
        },
        repeated=("--set", "--only", "--redo"),
        exit_code="0 if every item is done, 1 if one is not or you stop the run, 2 for a mistake in the command or the "
        "settings. With --only, just the items it names count.",
        examples=(
            "run trips.py:day_plan items/ --dry",
            "run trips.py:day_plan items/ --out runs/june",
        ),
    ),
    "watch": _Command(
        usage="watch RECORD [ITEM | --graph]",
        summary="follow a run or an item as it goes",
        about="Follow a run from another terminal until it ends. With an item, follow what its agents do. Ctrl-C stops "
        "the watching, not the run.",
        arguments={"RECORD": _RECORD, "ITEM": _ITEM},
        options={"--graph": _GRAPH},
        exit_code="that of the run; with an item, 0 if it is done and 1 if not",
        examples=("watch runs/june", "watch runs/june --graph", "watch runs/june heron"),
    ),
    "show": _Command(
        usage="show RECORD [ITEM [ATTEMPT] | --graph] [--json]",
        summary="see how a run, an item or an attempt went",
        about="Show how a run went. With an item, show each of its attempts, what stopped it, what it returned and "
        "where its files are. With an attempt, show what the agent did and what the checks found.",
        arguments={
            "RECORD": _RECORD,
            "ITEM": _ITEM,
            "ATTEMPT": "the number that the item's page gives it",
        },
        options={"--graph": _GRAPH, "--json": "print all of it as JSON, for a program"},
        exit_code="0, or 2 if there is no such record, item or attempt",
        examples=(
            "show runs/june",
            "show runs/june --graph",
            "show runs/june heron",
            "show runs/june heron 2",
            "show runs/june --json",
        ),
    ),
    "fetch": _Command(
        usage="fetch RECORD ITEM VERSION --to FOLDER",
        summary="bring back the files of an item as they were",
        about="Put the files of one version of an item into a folder on this computer. The page of the item lists its "
        "versions. If the sandbox provider keeps the files, a sandbox starts for this and is stopped afterwards.",
        arguments={
            "RECORD": _RECORD,
            "ITEM": _ITEM,
            "VERSION": "its ID, or the beginning of it",
        },
        needed=3,
        options={"--to FOLDER": "a new folder, or an empty one"},
        exit_code="0, or 2 if there is no such version or its files are gone",
        examples=("fetch runs/june heron 3f2a91c --to heron-before",),
    ),
    "providers": _Command(
        usage="providers [add NAME [--url URL]]",
        summary="see or add the services that have the models",
        about="Show the providers that every run on this machine can use, and whether their keys are there. With add, "
        "register one, or give another key to one that is there. It asks for the key, and does not show it. A program "
        "can write the key to the standard input.",
        arguments={
            "add": "register a provider",
            "NAME": "what you will write in front of its models, such as proxy; vercel and bedrock need only a key",
        },
        needed=0,
        options={
            "--url URL": "the address of an OpenAI-compatible API, such as https://plans.example.com/v1",
            "--region REGION": "the AWS region, for bedrock",
            "--use KIND": "vercel, bedrock or proxy, if the name does not say it",
        },
        exit_code="0, or 2 for a mistake in the command or in the providers",
        examples=(
            "providers",
            "providers add vercel",
            "providers add proxy --url https://plans.example.com/v1",
        ),
    ),
}


def main(arguments: Sequence[str]) -> int:
    """Run a command and return its exit code, which docs/cli.md explains."""
    name, *rest = arguments or [""]
    try:
        if name == "--version":
            print_all(f"minicomb {version('minicomb')}")
            return 0
        if name == "help":
            name, *rest = [*rest, "--help"]
        if name in ("", "--help", "-h"):
            print_all(*_overview())
            return 0 if name else 2
        if name not in _COMMANDS:
            raise SettingsError(f'there is no command "{name}"; {instead(name, _COMMANDS)}')
        if "--help" in rest or "-h" in rest:
            print_all(*_help(_COMMANDS[name]))
            return 0
        options = _parse(name, _COMMANDS[name], rest)
        does = {"run": _run, "watch": _watch, "show": _show, "fetch": _fetch, "providers": _providers}
        return does[name](options)
    except MinicombError as error:
        print_error(str(error))
        return 2
    except BrokenPipeError:  # As of `| head`. Python would fail when it writes the rest at the end.
        nowhere = os.open(os.devnull, os.O_WRONLY)
        for stream in (sys.stdout, sys.stderr):  # With `2>&1`, both go to the same pipe.
            os.dup2(nowhere, stream.fileno())
        return 1
    except OSError as error:
        print_error(f"{error.filename}: {error.strerror}" if error.filename else str(error))
        return 2
    except KeyboardInterrupt:
        return 1


# What is on the command line


def _parse(name: str, command: _Command, arguments: Sequence[str]) -> argparse.Namespace:
    """The arguments and options by name, as text. One that is not given is None, or an empty list."""
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False, exit_on_error=False)
    for argument in command.arguments:
        parser.add_argument(argument.lower(), nargs="?")
    flags = {flag: value for flag, _, value in (option.partition(" ") for option in command.options)}
    for flag, value in flags.items():
        if not value:
            parser.add_argument(flag, action="store_true")
        elif flag in command.repeated:
            parser.add_argument(flag, action="append", default=[])
        else:
            parser.add_argument(flag)

    usage = f"\n\n  minicomb {command.usage}\n  minicomb {name} --help"
    try:
        options, unknown = parser.parse_known_intermixed_args(arguments)
    except argparse.ArgumentError as error:
        problem = "needs a value" if flags.get(error.argument_name or "") else "takes no value"
        raise SettingsError(f"{error.argument_name} {problem}{usage}") from None
    if unknown:
        word = unknown[0].partition("=")[0]
        if word.startswith("-"):
            bare = {flag.lstrip("-"): flag for flag in flags}  # Every flag is like another by its dashes.
            meant = closest(word.lstrip("-"), bare)
            suggestion = f'did you mean "{bare[meant]}"?' if meant else instead("", flags)
            raise SettingsError(f"there is no option {word}; {suggestion}{usage}")
        raise SettingsError(f"{word or repr(word)} is one argument too many{usage}")
    for needed in list(command.arguments)[: command.needed]:
        if getattr(options, needed.lower()) is None:
            raise SettingsError(f"{needed} is missing{usage}")
    return options


def _overview() -> list[Text]:
    rows = ((typed(f"  minicomb {command.usage}"), command.summary) for command in _COMMANDS.values())
    commands = in_columns(*rows, width=_help_width())
    about = "Minicomb runs pipelines in which AI agents do the work and your checks decide what is good enough."
    more = "Add --help to a command to see what it takes. To write a pipeline, begin with"
    return [
        *in_columns((about,), (), width=_help_width()),
        *commands,
        *in_columns((), (more,), width=_help_width()),
        Text(f"{_DOCS}/pipelines.md"),
    ]


def _help(command: _Command) -> list[Text]:
    rows: list[tuple[str | Text, ...]] = [(f"  {name}", meaning) for name, meaning in command.arguments.items()]
    if command.options:
        rows.append(())
    for option, meaning in command.options.items():
        rows.append((typed(f"  {option}"), f"{meaning} *" if option.split()[0] in command.repeated else meaning))
    if command.repeated:
        rows += [(), ("", "* can be repeated")]
    return [
        typed(f"minicomb {command.usage}"),
        *in_columns((), (command.about,), (), width=_help_width()),
        *in_columns(*rows, width=_help_width()),
        Text("\nFor example:\n"),
        *(typed(f"  minicomb {example}") for example in command.examples),
        *in_columns((), (f"Exit code: {command.exit_code}",), (), width=_help_width()),
        Text(f"More: {_DOCS}/cli.md"),
    ]


def _help_width() -> int:
    return min(width_here(), READABLE)


# The commands


def _run(options: argparse.Namespace) -> int:
    if not options.out and not options.dry:
        raise SettingsError("--out RECORD is missing. It names the folder that keeps the run, such as --out runs/june.")
    if options.again not in (None, "rejected"):
        raise SettingsError(
            f"--again {options.again}: only rejected works here. Failed items always run again, and --redo STEP makes "
            "a step again in items that are done."
        )
    file = Path(options.settings or "minicomb.toml")
    overrides = dict(map(_override, options.set))
    if options.at_once is not None:
        if not re.fullmatch("[1-9][0-9]*", options.at_once):  # The settings would name `--set`, which nobody typed.
            raise SettingsError(f"--at-once {options.at_once}: expected a whole number, at least 1")
        overrides["run.at_once"] = options.at_once
    settings = load_settings(file if options.settings or file.exists() else None, overrides)
    load_keys(file.parent)
    items = Path(options.items) if options.items else None
    options.only = list(map(_id, options.only))
    try:
        pipeline = load_pipeline(options.pipeline)
    except SettingsError:
        raise
    except Exception as error:
        print_bug(error)
        return 2
    doubtful = doubts(pipeline, settings, file, overrides)

    out = Path(options.out) if options.out else None
    chosen = {
        "only": options.only,
        "again": ("failed", "rejected") if options.again else ("failed",),
        "redo": options.redo,
    }
    command = Command(os.getcwd(), _to_repeat(options))
    events = _read(Record(out))[1] if out else []
    if out and not items:
        before = fold(events)
        if before.pipeline == pipeline.name and before.items.keys() - {"item"}:  # A run without ITEMS has only that.
            begun = Record(out).command
            with_items = begun is not None and not [*begun.arguments, "--"][2].startswith("--")
            go_on = f" To go on with that run:\n\n  {to_resume(Record(out), before)}" if with_items else ""
            raise SettingsError(f"ITEMS is missing, and {out} has the items of a folder.{go_on}")
    if options.dry:
        plan = asyncio.run(check_run(pipeline, items, settings, out, **chosen))
        if plan.items:
            doubtful += asyncio.run(doubts_about_models(settings)) + doubts_about_saves(settings, out, plan.items)
        print_all(*describe_plan(pipeline.name, plan.items, settings))
        if out and events:
            start = {"pipeline": pipeline.name, "only": options.only, "items": plan.items, "changed": plan.changed}
            state = fold([*events, Event("run_started", time.time(), data=start)])
            print_all(Text(), *describe_resumed(Record(out), state, command))
        if doubtful or plan.items:
            print_all(Text())
        for doubt in doubtful:
            print_note(doubt)
        if plan.items:
            print_all("Nothing was started." if doubtful else "Ready to run. Nothing was started.")
            print_all(typed(f"To start it, {'leave out --dry' if out else 'put --out RECORD in place of --dry'}."))
        return 0
    assert out
    if to_run := items_to_run(items, out, **chosen):
        doubtful += asyncio.run(doubts_about_models(settings)) + doubts_about_saves(settings, out, to_run)
    for doubt in doubtful:
        print_note(doubt)
    record = Record(out.absolute())  # A step may change the current folder.
    run = functools.partial(run_pipeline, pipeline, items, out, settings, command=command, **chosen)
    stopping = threading.Event()

    def note() -> str:
        if stopping.is_set():
            return "The run is stopping its sandboxes. The record keeps what is finished."
        return "Ctrl-C stops the run. The record keeps what is finished."

    with suppress(_Stopped), display(events, note=note, watch=_watching(record)) as show:
        _follow(run, show, stopping)
    return _finish(record)


def _id(typed: str) -> str:
    """The item that was meant, also when the shell completed the name of its folder."""
    path = Path(typed)
    return path.name if path.name and (len(path.parts) == 1 or path.is_dir()) else typed


def _to_repeat(options: argparse.Namespace) -> tuple[str, ...]:
    """What someone would type to go on with this run, without the record and without what holds for this run only."""
    arguments = ["run", options.pipeline, *([options.items] if options.items else [])]
    for flag, value in (("--settings", options.settings), ("--at-once", options.at_once)):
        arguments += [flag, value] if value else []
    for value in options.set:
        arguments += ["--set", value]
    return tuple(arguments)


def _override(text: str) -> tuple[str, str]:
    key, equals, value = text.partition("=")
    if not key or not equals:
        raise SettingsError(f"--set {text}: write it as KEY=VALUE, such as --set run.attempts=5")
    return key, value


class _Stopped(Exception):
    """A run was stopped before its end, and its record is closed."""


def _follow(run: Callable[..., Awaitable[RunState]], show: Callable[[Event], None], stopping: threading.Event) -> None:
    """Call `run` and give its events to `show`, and set `stopping` once it is told to stop. Raise `_Stopped` when it
    was stopped before its end. If it had not started, that is `KeyboardInterrupt`, and if nobody reads the output any
    more, `BrokenPipeError`.

    Ctrl-C, `kill`, a closed terminal, and a closed pipe such as `| head` stop it. It is cancelled only once, however
    many signals come, because a second time would cut short the stopping of its sandboxes. Only when a pipeline blocks
    the event loop for a second does the next signal interrupt it where it is.
    """
    task: asyncio.Task[None] | None = None
    started = ended = False
    asked_at: float | None = None
    unread = False
    still_busy = threading.Timer(2, _say, ["The run has ended, but code in a thread is still running. Ctrl-C ends it."])
    still_busy.daemon = True

    async def wait() -> None:
        nonlocal task, ended
        task = asyncio.current_task()
        try:
            await run(on_event=on_event)
            ended = True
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
            stopping.set()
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
        if not ended:
            raise (_Stopped if started else KeyboardInterrupt) from None
    finally:
        still_busy.cancel()
        for number, handler in before.items():
            signal.signal(number, handler)


def _say(text: str) -> None:
    with suppress(OSError):  # There may be nobody left to tell.
        print(text, file=sys.stderr)


def _open(command: str, options: argparse.Namespace) -> Record:
    """The record that was named. For an item in its place, raise an error with the command that was probably meant."""
    if vars(options).get("graph") and options.item:
        raise SettingsError("--graph draws a whole run, so it takes no item")
    path = Path(os.path.abspath(options.record))  # Without `..`, because a folder around it may be a record.
    item, *attempt = [options.item, *filter(None, [vars(options).get("attempt")])]
    if is_record(path):
        return Record(Path(options.record))
    if item and is_record(Path(item)):
        record, rest = Path(item), [path.name, *attempt]
    elif around := next((folder for folder in path.parents if is_record(folder)), None):
        record, rest = around, [*path.relative_to(around).parts[1:2], *filter(None, [item, *attempt])]  # items/heron
    else:
        return open_record(Path(options.record))  # It says what there is.
    if command == "watch":
        rest = rest[:1]  # It has no attempts.
    meant = " ".join(["minicomb", command, path_here(record), *map(as_argument, rest)])
    raise SettingsError(f"{options.record} is not a record. Did you mean this?\n\n  {meant}")


def _watch(options: argparse.Namespace) -> int:
    record = _open("watch", options)
    phase, events = _read(record)
    if options.item:
        options.item = _id(options.item)
        record.item(options.item)  # Raises an error for an unknown one.

    def goes_on() -> bool:
        ended = options.item and fold(events).items[options.item].ended_at is not None
        return phase == "live" and not ended

    if goes_on():
        note = "Ctrl-C stops only the watching. The run goes on."
        try:
            with display(
                events[:-1], item=options.item, graph=options.graph, note=lambda: note, watch=_watching(record)
            ) as show:
                seen = max(len(events) - 1, 0)  # The last one makes it draw what there is.
                while True:
                    started = time.monotonic()
                    for event in events[seen:]:
                        show(event)
                    seen = len(events)
                    if not goes_on():
                        break
                    # Reading a long record takes a while, so rest longer after one.
                    time.sleep(max(0.2, 4 * (time.monotonic() - started)))
                    phase, events = _read(record)
        except KeyboardInterrupt:
            again = _watching(record, options.item) + (" --graph" if options.graph else "")
            _say(f"The run goes on. To follow it again: {again}")
            raise
    return _finish(record, options.item, graph=options.graph)


def _watching(record: Record, item: str | None = None) -> str:
    """The command that follows a run or an item."""
    return f"minicomb watch {path_here(record.path)}" + (f" {as_argument(item)}" if item else "")


def _show(options: argparse.Namespace) -> int:
    record = _open("show", options)
    phase, events = _read(record)
    state = fold(events)
    if options.item:
        options.item = _id(options.item)
        record.item(options.item, state)  # Raises an error for an unknown one.
    history = Parts(options.item, events) if options.item else None
    if options.json:
        now = time.time()
        if history and options.attempt:
            data = attempt_data(record, history, numbered(history, options.attempt), now)
        elif history:
            data = history_data(record, state.items[options.item], history, now)
        else:
            data = run_data(record, phase, state, Stages(events), now)
        print_json(data)
    elif history and options.attempt:
        print_all(*describe_part(record, state, history, options.attempt))
    elif history:
        print_all(*describe_item(record, phase, state, history))
    else:
        print_all(*describe_run(record, phase, state, Stages(events) if options.graph else None))
    return 0


def _fetch(options: argparse.Namespace) -> int:
    if options.to is None:
        raise SettingsError("--to FOLDER is missing. It names a new folder for the files, such as --to heron-before.")
    record, id, to = _open("fetch", options), _id(options.item), Path(options.to)
    if begun := record.command:  # The key of the sandbox provider is where the run found it.
        load_keys((Path(begun.folder) / _settings_file(begun)).parent)
    load_keys(Path())

    async def work() -> list[str]:
        task = asyncio.current_task()
        assert task
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):  # However many come, the sandbox is stopped.
            asyncio.get_running_loop().add_signal_handler(number, task.cancel)
        return await fetch(record, id, options.version, to)

    try:
        left = asyncio.run(work())
    except asyncio.CancelledError:
        return 1
    print_all(f"The files of {id} are in {path_here(to)}/")
    for sandbox in left:
        print_note(f"the sandbox {sandbox} could not be stopped; it stops by itself within an hour")
    return 0


def _settings_file(command: Command) -> str:
    """The settings of a run, as its command names them."""
    named = [*command.arguments]
    return named[named.index("--settings") + 1] if "--settings" in named else "minicomb.toml"


def _providers(options: argparse.Namespace) -> int:
    given = {"use": options.use, "url": options.url, "region": options.region}
    if options.add is None and not any(given.values()):
        print_all(*describe_providers(width_here()))
        return 0
    if options.add != "add" or options.name is None:
        problem = f'there is no "{options.add}" for providers, only add'
        if options.add in (None, "add"):
            problem = "NAME is missing" if options.add else "add NAME is missing"
        raise SettingsError(f"{problem}\n\n  minicomb providers\n  minicomb providers add NAME --url URL")
    print_all(*add_provider(options.name, {name: value for name, value in given.items() if value}))
    return 0


def _read(record: Record) -> tuple[Phase, list[Event]]:
    """How the run stands, and its events. One that died gets the end that it could not write, so that its clock stands
    still and none of its items seems to be running."""
    live = record.live  # Asked first. Otherwise a run that ends now could end unseen.
    events = record.events()
    if live:
        return "live", events
    if events and events[-1].kind == "run_ended":
        return "ended", events
    return "died", [*events, Event("run_ended", at=events[-1].at)] if events else []


def _finish(record: Record, item: str | None = None, *, graph: bool = False) -> int:
    """Show how a run or an item went, and return its exit code."""
    phase, events = _read(record)
    state = fold(events)
    if item:
        print_all(*describe_item(record, phase, state, Parts(item, events)))
    else:
        print_all(*describe_run(record, phase, state, Stages(events) if graph else None))
    ids = [item] if item else asked_for(state)
    return 0 if ids and all(state.items[id].status == "done" for id in ids) else 1


def entry() -> None:
    code = main(sys.argv[1:])
    if any(thread.name.startswith("asyncio_") for thread in threading.enumerate()):
        sys.stdout.flush()
        os._exit(code)  # Code hangs in a thread. Python cannot stop it, and would wait for it for ever.
    sys.exit(code)
