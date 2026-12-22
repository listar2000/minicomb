"""The command line. See docs/cli.md."""

from __future__ import annotations

import argparse
import asyncio
import difflib
import functools
import os
import re
import signal
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Collection, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv
from rich.text import Text

from minicomb.cli.display import display, render
from minicomb.cli.output import (
    Phase,
    describe_done,
    describe_item,
    describe_next,
    describe_plan,
    in_columns,
    print_all,
    print_bug,
    print_error,
    typed,
)
from minicomb.engine.events import Event, RunState, fold, sum_steps
from minicomb.engine.record import Record, open_record
from minicomb.engine.runner import check_run, load_pipeline, run_pipeline
from minicomb.errors import MinicombError, SettingsError
from minicomb.settings import load_settings


@dataclass(frozen=True)
class _Command:
    """What a command takes. Its help and its parser are both made from this."""

    usage: str
    summary: str
    about: str
    arguments: dict[str, str]
    """What each one is, in their order. The first one is needed."""
    options: dict[str, str] = field(default_factory=dict)
    """What each one does, by its flag and the name of its value, if it takes one."""
    repeated: tuple[str, ...] = ()
    """The flags that can be given more than once."""
    examples: tuple[str, ...] = ()


_RECORD = "the folder that --out named"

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
        examples=(
            "run trips.py:day_plan items/ --dry",
            "run trips.py:day_plan items/ --out runs/june",
        ),
    ),
    "watch": _Command(
        usage="watch RECORD",
        summary="follow a run as it goes",
        about="Follow a run from another terminal until it ends. Ctrl-C stops the watching, not the run.",
        arguments={"RECORD": _RECORD},
        examples=("watch runs/june",),
    ),
    "show": _Command(
        usage="show RECORD [ITEM]",
        summary="see how a run or an item went",
        about="Show how a run went. With an item, show its steps, its problems, what it returned and its files.",
        arguments={"RECORD": _RECORD, "ITEM": "an item's ID, which is the name of its folder"},
        examples=("show runs/june", "show runs/june heron"),
    ),
}


def main(arguments: Sequence[str]) -> int:
    """Run a command and return its exit code, which docs/cli.md explains."""
    name, *rest = arguments or [""]
    try:
        if name in ("", "--help", "-h"):
            print_all(*_overview())
            return 0 if name else 2
        if name not in _COMMANDS:
            raise SettingsError(f"there is no command {name}{_meant(name, _COMMANDS)}")
        if "--help" in rest or "-h" in rest:
            print_all(*_help(_COMMANDS[name]))
            return 0
        options = _parse(name, _COMMANDS[name], rest)
        return {"run": _run, "watch": _watch, "show": _show}[name](options)
    except MinicombError as error:
        print_error(str(error))
        return 2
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
            raise SettingsError(f"there is no option {word}{_meant(word, flags)}{usage}")
        raise SettingsError(f"{word or repr(word)} is one argument too many{usage}")
    needed = next(iter(command.arguments))
    if getattr(options, needed.lower()) is None:
        raise SettingsError(f"{needed} is missing{usage}")
    return options


def _meant(word: str, known: Collection[str]) -> str:
    close = difflib.get_close_matches(word, known, n=1)
    return f"; did you mean {close[0]}?" if close else ""


def _overview() -> list[Text]:
    commands = in_columns(*((typed(f"  minicomb {command.usage}"), command.summary) for command in _COMMANDS.values()))
    return [
        Text("Minicomb runs pipelines in which AI agents do the work and your checks decide what is good enough.\n"),
        *commands,
        Text("\nAdd --help to a command to see what it takes."),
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
        *in_columns((), (command.about,), ()),
        *in_columns(*rows),
        Text("\nFor example:\n"),
        *(typed(f"  minicomb {example}") for example in command.examples),
    ]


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
    load_dotenv(file.parent / ".env")
    items = Path(options.items) if options.items else None
    try:
        pipeline = load_pipeline(options.pipeline)
    except SettingsError:
        raise
    except Exception as error:
        print_bug(error)
        return 2

    if options.dry:
        ids = check_run(pipeline, items, settings, only=options.only)
        print_all(*describe_plan(pipeline.name, ids, settings), Text("\nReady to run. Nothing was started."))
        if options.redo or (options.out and Path(options.out).exists()):
            print_all(Text("The record was not checked."))
        print_all(typed(f"To start it, {'leave out --dry' if options.out else 'put --out RECORD in place of --dry'}."))
        return 0
    record = Record(Path(options.out))
    run = functools.partial(
        run_pipeline,
        pipeline,
        items,
        record.path,
        settings,
        only=options.only,
        again=("failed", "rejected") if options.again else ("failed",),
        redo=options.redo,
    )
    with display(record.events()) as show:
        state = _follow(run, show)
    return _finish(record.path, "ended", state)


def _override(text: str) -> tuple[str, str]:
    key, equals, value = text.partition("=")
    if not key or not equals:
        raise SettingsError(f"--set {text}: write it as KEY=VALUE, such as --set run.attempts=5")
    return key, value


def _follow(run: Callable[..., Awaitable[RunState]], show: Callable[[Event], None]) -> RunState:
    """Call `run`, give its events to `show`, and return its state. Raise `KeyboardInterrupt` when it was stopped before
    its end.

    Ctrl-C, `kill`, a closed terminal, and a closed pipe such as `| head` stop it. It is cancelled only once, however
    many signals come, because a second time would cut short the stopping of its sandboxes. Only when a pipeline blocks
    the event loop for a second does the next signal interrupt it where it is.
    """
    task: asyncio.Task[None] | None = None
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
        nonlocal unread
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
        if state is None:
            raise KeyboardInterrupt from None
    finally:
        still_busy.cancel()
        for number, handler in before.items():
            signal.signal(number, handler)
    assert state
    return state


def _say(text: str) -> None:
    with suppress(OSError):  # There may be nobody left to tell.
        print(text, file=sys.stderr)


def _watch(options: argparse.Namespace) -> int:
    record = open_record(Path(options.record))
    phase, events = _read(record)
    # What happened in earlier runs is no news.
    seen = max((number for number, event in enumerate(events) if event.kind == "run_started"), default=0)
    reading_s = 0.0
    with suppress(KeyboardInterrupt), display(events[:seen]) as show:
        while True:
            for event in events[seen:]:
                show(event)
            seen = len(events)
            if phase != "live":
                break
            time.sleep(max(0.2, 4 * reading_s))  # Reading a long record takes a while, so rest longer after one.
            started = time.monotonic()
            phase, events = _read(record)
            reading_s = time.monotonic() - started
    return _finish(record.path, phase, fold(events))


def _show(options: argparse.Namespace) -> int:
    record = open_record(Path(options.record))
    phase, events = _read(record)
    state = fold(events)
    if options.item:
        item = record.item(options.item, state)
        print_all(*describe_item(item, state.items[item.id], sum_steps(events, item.id)))
        return 0
    print_all(render(state, now=time.time()))
    if done := describe_done(record, state):
        print_all(Text(), *done)
    print_all(*describe_next(record.path, phase, state))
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
    return "died", [*events, Event("run_ended", at=events[-1].at if events else 0)]


def _finish(record: Path, phase: Phase, state: RunState) -> int:
    """Say what to do next, and return the exit code of the run."""
    print_all(*describe_next(record, phase, state))
    ids = state.only or tuple(state.items)
    return 0 if ids and all(state.items[id].status == "done" for id in ids) else 1


def entry() -> None:
    code = main(sys.argv[1:])
    if any(thread.name.startswith("asyncio_") for thread in threading.enumerate()):
        sys.stdout.flush()
        os._exit(code)  # Code hangs in a thread. Python cannot stop it, and would wait for it for ever.
    sys.exit(code)
