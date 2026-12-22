"""The command line. See docs/cli.md."""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import difflib
import functools
import io
import json
import os
import re
import shlex
import signal
import sys
import threading
import time
import traceback
from collections.abc import Awaitable, Callable, Collection, Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from rich.console import Console, Group, RenderableType
from rich.table import Table
from rich.text import Text

from minicomb._display import MARKS, WIDEST, clean, cost, display, duration, flow, many, render, tokens
from minicomb.errors import MinicombError, SettingsError
from minicomb.events import Event, ItemState, RunState, Status, fold
from minicomb.record import ItemRecord, Record, open_record
from minicomb.runner import check_run, load_pipeline, run_pipeline
from minicomb.settings import Settings, load_settings


@dataclass(frozen=True)
class _Command:
    """What a command takes. Its help and its parser are both made from this."""

    usage: str
    summary: str
    about: str
    arguments: dict[str, str]
    """What each one is, in their order. The first one is needed."""
    options: dict[str, str] = field(default_factory=dict)
    """What each one does, by its flag and the name of its value. A `*` at the end says that it can be repeated."""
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
            "--set KEY=VALUE": "override a setting, such as run.attempts=5 *",
            "--at-once N": "run this many items at the same time",
            "--only ID": "run only this item *",
            "--again rejected": "also run rejected items; failed ones always run again",
            "--redo STEP": "make this step again, in every item that called it *",
            "--dry": "check everything, print it, and start nothing",
        },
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
            _print(_overview())
            return 0 if name else 2
        if name not in _COMMANDS:
            raise SettingsError(f"there is no command {name}{_meant(name, _COMMANDS)}")
        if "--help" in rest or "-h" in rest:
            _print(_help(_COMMANDS[name]))
            return 0
        options = _parse(name, _COMMANDS[name], rest)
        return {"run": _run, "watch": _watch, "show": _show}[name](options)
    except (MinicombError, OSError) as error:
        _print_error(error)
        return 2
    except KeyboardInterrupt:
        return 1


# What is on the command line


def _parse(name: str, command: _Command, arguments: Sequence[str]) -> argparse.Namespace:
    """The arguments and options by name, as text. One that is not given is None, or an empty list."""
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False, exit_on_error=False)
    for argument in command.arguments:
        parser.add_argument(argument.lower(), nargs="?")
    for option, meaning in command.options.items():
        flag, _, value = option.partition(" ")
        if not value:
            parser.add_argument(flag, action="store_true")
        elif meaning.endswith("*"):
            parser.add_argument(flag, action="append", default=[])
        else:
            parser.add_argument(flag)

    usage = f"\n\n  minicomb {command.usage}\n  minicomb {name} --help"
    try:
        options, unknown = parser.parse_known_intermixed_args(arguments)
    except argparse.ArgumentError as error:
        raise SettingsError(f"{error.argument_name} needs a value{usage}") from None
    if unknown:
        word = unknown[0].partition("=")[0]
        flags = [option.split()[0] for option in command.options]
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


def _overview() -> RenderableType:
    commands = _grid()
    for command in _COMMANDS.values():
        commands.add_row(_usage(f"  minicomb {command.usage}"), command.summary)
    return Group(
        "Minicomb runs pipelines in which agents edit a folder until your checks pass.\n",
        commands,
        "\nAdd --help to a command to see what it takes.",
    )


def _help(command: _Command) -> RenderableType:
    names = _grid()
    for name, meaning in command.arguments.items():
        names.add_row(_usage(f"  {name}"), meaning)
    if command.options:
        names.add_row()
    for name, meaning in command.options.items():
        names.add_row(_usage(f"  {name}"), meaning)
    if command.options:
        names.add_row()
        names.add_row("", "* can be repeated")
    examples = _usage("\n".join(f"  minicomb {example}" for example in command.examples))
    return Group(_usage(f"minicomb {command.usage}"), f"\n{command.about}\n", names, "\nFor example:\n", examples)


def _usage(text: str) -> Text:
    """Colour what is typed as it stands. The rest stands for something else."""
    usage = Text(text)
    usage.highlight_regex(r"\bminicomb [a-z]+|--[a-z-]+( rejected)?", "bold cyan")
    return usage


# The commands


def _run(options: argparse.Namespace) -> int:
    if not options.out and not options.dry:
        raise SettingsError("--out RECORD is missing. It names the folder that keeps the run, such as --out runs/june.")
    if options.again not in (None, "rejected", "failed"):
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
        _print_bug(error)
        return 2

    if options.dry:
        ids = check_run(pipeline, items, settings, only=options.only)
        _print(_plan(pipeline.name, ids, settings))
        start = "leave out --dry" if options.out else "put --out RECORD in place of --dry"
        _print(_usage(f"\nReady to run. Nothing was started.\nTo start it, {start}."))
        return 0
    record = Path(options.out)
    run = functools.partial(
        run_pipeline,
        pipeline,
        items,
        record,
        settings,
        only=options.only,
        again=("failed", options.again) if options.again else ("failed",),
        redo=options.redo,
    )
    with display() as show:
        _follow(run, show)
    return _finish(record, "ended", open_record(record).state())


def _override(text: str) -> tuple[str, str]:
    key, equals, value = text.partition("=")
    if not key or not equals:
        raise SettingsError(f"--set {text}: write it as KEY=VALUE, such as --set run.attempts=5")
    return key, value


def _follow(run: Callable[..., Awaitable[RunState]], show: Callable[[Event], None]) -> None:
    """Call `run` and give its events to `show` until it ends. Raise `KeyboardInterrupt` when it was stopped before.

    Ctrl-C, `kill`, a closed terminal, and a closed pipe such as `| head` stop it. It is cancelled only once, however
    often Ctrl-C is pressed, because a second time would cut short the stopping of its sandboxes.
    """
    task: asyncio.Task[None] | None = None
    asked = unread = False

    async def wait() -> None:
        nonlocal task
        task = asyncio.current_task()
        await run(on_event=on_event)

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
        text = "Still stopping. A sandbox that is left behind costs money."
        if not task.cancelling():
            task.cancel()
            text = "Stopping the sandboxes. The record is kept."
        with suppress(OSError):  # There may be nobody left to tell.
            print(text, file=sys.stderr)

    def on_signal(*_: object) -> None:
        nonlocal asked
        if task is None or task.done() or (asked and not task.cancelling()):
            raise KeyboardInterrupt  # There is nothing to stop, or the pipeline's own code blocks the event loop.
        asked = True
        task.get_loop().call_soon_threadsafe(stop)

    signals = [signal.SIGINT, signal.SIGTERM, signal.SIGHUP]
    # `nohup` makes Python ignore one of them, and then it stays so.
    before = {number: signal.getsignal(number) for number in signals if signal.getsignal(number) != signal.SIG_IGN}
    try:
        for number in before:
            signal.signal(number, on_signal)
        asyncio.run(wait())
    except asyncio.CancelledError:
        raise KeyboardInterrupt from None
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def _watch(options: argparse.Namespace) -> int:
    record = open_record(Path(options.record))
    phase, events, seen = "live", [], 0
    try:
        with display() as show:
            while phase == "live":
                started = time.monotonic()
                phase, events = _read(record)
                for event in events[seen:]:
                    show(event)
                seen = len(events)
                if phase == "live":  # Reading a long record takes a while, so rest longer after one.
                    time.sleep(max(0.2, 4 * (time.monotonic() - started)))
    except KeyboardInterrupt:
        pass
    return _finish(record.path, phase, fold(events))


def _show(options: argparse.Namespace) -> int:
    record = open_record(Path(options.record))
    phase, events = _read(record)
    state = fold(events)
    if options.item:
        _print(_item(record.item(options.item), state.items[options.item], events))
        return 0
    _print(render(state, now=time.time()))
    if state.count("done"):
        _print(Group("", _returned(record, state)))
    _print(_next(record.path, phase, state, listed=True))
    return 0


type _Phase = Literal["live", "ended", "died"]


def _read(record: Record) -> tuple[_Phase, list[Event]]:
    """How the run stands, and its events. One that died gets the end that it could not write, so that its clock stands
    still and none of its items seems to be running."""
    live = record.live  # Asked first. Otherwise a run that ends now could end unseen.
    events = record.events()
    if live:
        return "live", events
    if events and events[-1].kind == "run_ended":
        return "ended", events
    return "died", [*events, Event("run_ended", at=events[-1].at if events else 0)]


def _finish(record: Path, phase: _Phase, state: RunState) -> int:
    """Say what to do next, and return the exit code of the run."""
    _print(_next(record, phase, state, listed=False))
    ids = state.only or tuple(state.items)
    return 0 if ids and all(state.items[id].status == "done" for id in ids) else 1


# What the commands print


def _console(*, stderr: bool = False) -> Console:
    return Console(stderr=stderr, highlight=False, markup=False, emoji=False)


def _print(what: RenderableType) -> None:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")  # Not every encoding has our marks, or what an agent writes.
    _console().print(what)


def _print_error(error: Exception) -> None:
    text = f"{error.filename}: {error.strerror}" if isinstance(error, OSError) and error.filename else str(error)
    console = _console(stderr=True)
    console.print(Text.assemble(("error: ", "bold red"), _usage(text)), soft_wrap=not console.is_terminal)


def _print_bug(error: Exception) -> None:
    """Show where the pipeline's own code broke while it was imported."""
    around = ("importlib", str(Path(__file__).parent))
    trace = error.__traceback__
    while trace and any(part in trace.tb_frame.f_code.co_filename for part in around):
        trace = trace.tb_next
    _print_error(MinicombError("the pipeline cannot be imported\n"))
    print("".join(traceback.format_exception(type(error), error, trace)), end="", file=sys.stderr)


def _name_of(path: Path) -> str:
    """A path as one would type it here."""
    path = path.absolute()
    return shlex.quote(str(path.relative_to(Path.cwd()) if path.is_relative_to(Path.cwd()) else path))


def _grid(*columns: Literal["left", "right"], style: str = "") -> Table:
    """Columns that line up, and a last one that wraps. `style` is that of the first."""
    grid = Table.grid(padding=(0, 3, 0, 0))
    for justify in columns or ("left",):
        grid.add_column(justify=justify, style=style, no_wrap=True)
        style = ""
    grid.add_column()
    return grid


def _next(record: Path, phase: _Phase, state: RunState, *, listed: bool) -> RenderableType:
    """What one can do after a run. `listed` says that what each item returned has been shown."""
    show = f"minicomb show {_name_of(record)}"
    stopped = [item.id for item in state.items.values() if item.status in ("rejected", "failed")]
    lines = _grid()
    if phase == "live":
        lines.add_row(_usage(f"minicomb watch {_name_of(record)}"), "follow the run, which goes on")
    if stopped:
        lines.add_row(_usage(f"{show} {shlex.quote(stopped[0])}"), f"what stopped {clean(stopped[0])}")
    elif state.count("done"):
        item = next(item.id for item in state.items.values() if item.status == "done")
        lines.add_row(
            *(_usage(show), "what each item returned")
            if not listed
            else (_usage(f"{show} {shlex.quote(item)}"), "its steps and files")
        )
    if state.count("rejected") and phase != "live":
        lines.add_row(_usage("minicomb run ... --again rejected"), "run the rejected items again")
    died = ["", "This run died before it could end. What it had saved is kept."] if phase == "died" else []
    return Group(*died, *(["", lines] if lines.row_count else []))


def _plan(name: str, ids: Sequence[str], settings: Settings) -> RenderableType:
    """What a run would do. The settings are named as `--set` names them, without those that keep their default."""
    tables: dict[str, list[str]] = {}
    if settings.pipeline:
        tables["pipeline"] = [_pair(key, value) for key, value in settings.pipeline.items()]
    tables["run"] = _given(settings.run, always=("at_once", "attempts", "retries"))
    for kind, named, always in (
        ("agent", settings.agents, ("harness", "model")),
        ("llm", settings.llms, ("model",)),
        ("sandbox", settings.sandboxes, ("use",)),
        ("endpoint", settings.endpoints, ("use",)),
    ):
        for key, table in named.items():
            tables[f"{kind}.{key}"] = _given(table, always=always)
    if trials := _given(settings.trials):
        tables["trials"] = trials

    width = min(_console().width, WIDEST)
    left = max(map(len, tables)) + 3
    lines = [Text.assemble((name, "bold"), (f"   {many(len(ids), 'item')}", "dim")), Text()]
    lines += flow(
        [Text(clean(id)) for id in ids[:20]] + ([Text(f"and {len(ids) - 20} more")] if ids[20:] else []), width
    )
    lines.append(Text())
    for key, given in tables.items():
        for line in flow([Text(pair) for pair in given], width - left):
            lines.append(Text.assemble((f"{key:<{left}}", "cyan"), line))
            key = ""
    return Group(*lines)


def _given(table: Any, *, always: Collection[str] = ()) -> list[str]:
    """The values of a settings table that are not the built-in ones, and those that `always` names."""
    pairs = []
    for part in dataclasses.fields(table):
        value = getattr(table, part.name)
        default = part.default_factory() if callable(part.default_factory) else part.default
        if part.name in always or (value != default and part.name != "name"):
            pairs.append(_pair(part.name, value))
    return pairs


def _pair(key: str, value: Any) -> str:
    return f"{key} = {_json(value)}"


def _returned(record: Record, state: RunState) -> RenderableType:
    """The items that are done, and what the pipeline returned for each."""
    mark, style = MARKS["done"]
    rows = _grid("left", "right", "right")
    for item in state.items.values():
        if item.status == "done":
            seconds = (item.ended_at or 0) - (item.started_at or 0)
            value = record.item(item.id).value
            rows.add_row(
                Text.assemble((mark, style), " ", (clean(item.id), "bold")),
                duration(seconds),
                cost(item.cost_usd),
                "" if value is None else Text(_json(value), overflow="ellipsis", no_wrap=True),
            )
    return rows


def _json(value: Any, *, indent: int | None = None) -> str:
    """A value as JSON. An agent may have written the text in it, so nothing in it can change the terminal."""
    text = json.dumps(value, ensure_ascii=False, indent=indent, default=str)
    return "".join(c if c.isprintable() or c == "\n" else json.dumps(c)[1:-1] for c in text)


@dataclass
class _Step:
    """What a step of an item came to, with the steps inside it, over all runs."""

    status: Status = "running"
    started_at: float = 0
    seconds: float = 0
    attempts: int = 0
    tokens: int = 0
    cost_usd: float = 0


def _steps(events: Iterable[Event], id: str) -> dict[str, _Step]:
    """The steps that an item called when it last ran, by their path, in the order they started."""
    steps: dict[str, _Step] = {}
    called: list[str] = []

    def end(step: _Step, status: Status, at: float) -> None:
        step.status = status
        step.seconds += at - step.started_at

    for event in events:
        path = event.step or ""
        around = [step for outer, step in steps.items() if f"{path}/".startswith(f"{outer}/")]
        if event.kind == "run_ended":
            for step in steps.values():
                if step.status == "running":  # It was cut off.
                    end(step, "waiting", event.at)
        elif event.item != id:
            continue
        elif event.kind == "item_started":
            called = []
        elif event.kind == "step_started":
            called.append(path)
            step = steps.setdefault(path, _Step())
            step.status, step.started_at = "running", event.at
        elif event.kind == "step_ended":
            end(steps[path], event.data["outcome"], event.at)
        elif event.kind == "attempt_started":
            for step in around:
                step.attempts += 1
        elif event.kind == "usage":
            for step in around:
                step.tokens += event.data["input_tokens"] + event.data["output_tokens"]
                step.cost_usd += event.data["cost_usd"] or 0
    return {path: steps[path] for path in called}


def _item(item: ItemRecord, state: ItemState, events: Iterable[Event]) -> RenderableType:
    """How an item ended, its steps, its problems, what it returned and where its files are."""
    mark, style = MARKS[state.status]
    title = _grid("left", "left")
    title.add_row(
        Text.assemble((mark, style), " ", (clean(item.id), "bold")),
        Text(state.status, style),
        clean(state.reason or ""),
    )
    steps = _grid("left", "right", "right", "right")
    steps.add_row(*(Text(name, "dim") for name in ("  step", "time", "attempts", "tokens", "cost")))
    for path, step in _steps(events, item.id).items():
        *outer, name = path.split("/")
        now = time.time() - step.started_at if step.status == "running" else 0
        steps.add_row(
            Text.assemble(MARKS[step.status], " ", "  " * len(outer), clean(name)),
            duration(step.seconds + now),
            str(step.attempts or ""),
            tokens(step.tokens) if step.tokens else "",
            cost(step.cost_usd) if step.tokens else "",
        )
    facts = _grid(style="cyan")
    told = len(item.problems) == 1 and (state.reason or "").endswith(item.problems)  # As the reason of a loop does.
    for problem in () if told else item.problems:
        facts.add_row("problem", clean(problem))
    if item.value is not None:
        value = _json(item.value)
        facts.add_row("returned", value if len(value) <= 60 else _json(item.value, indent=2))
    facts.add_row("files", f"{_name_of(item.workspace.path)}/")
    last = item.calls[-1] if item.calls else None
    if state.status == "rejected" and last and last.outcome == "rejected" and last.name.endswith(".work"):
        facts.add_row("last attempt", f"{_name_of(last.files.path)}/")
    return Group(title, "", steps, "", facts)


def entry() -> None:
    code = main(sys.argv[1:])
    if any(thread.name.startswith("asyncio_") for thread in threading.enumerate()):
        sys.stdout.flush()
        os._exit(code)  # A check hangs in a thread. Python cannot stop it, and would wait for it for ever.
    sys.exit(code)
