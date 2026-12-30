"""What the commands print, apart from the page of a run. Nothing that someone may copy is ever cut: a path, an ID or a
command."""

from __future__ import annotations

import dataclasses
import io
import shlex
import sys
import time
import traceback
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from rich.console import Console, RenderableType
from rich.text import Text

from minicomb.cli.graph_page import graph_page
from minicomb.cli.item_page import item_page, part_page
from minicomb.cli.run_page import asked_for, final_page, goes_on, no_more
from minicomb.cli.text import (
    ENDLESS,
    MARKS,
    READABLE,
    as_argument,
    as_json,
    clean,
    cost,
    flow,
    in_columns,
    in_shell_lines,
    many,
    offered,
    only_option,
    path_here,
    typed,
    when,
    wrap,
)
from minicomb.engine.events import ItemState, RunState
from minicomb.engine.history import Part, spent_by_agent
from minicomb.engine.record import Command, Record
from minicomb.engine.stages import Stages
from minicomb.errors import MinicombError
from minicomb.settings import SandboxSettings, Settings

type Phase = Literal["live", "ended", "died"]
"""How a run stands. One that died did not write its end."""


def print_all(*parts: RenderableType) -> None:
    """Print lines. The terminal wraps one that is too long, so it can still be copied."""
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")  # Not every encoding has our marks, or what an agent writes.
    for part in parts:
        _console().print(part, soft_wrap=True)


def print_json(value: Any) -> None:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # As JSON has to be, wherever it goes.
    print(as_json(value, indent=2), flush=True)


def print_error(text: str) -> None:
    _print_told(("error: ", "bold red"), text)


def print_note(text: str) -> None:
    """Something that may be a mistake, but does not have to be."""
    _print_told(("note: ", "bold yellow"), text)


def _print_told(mark: tuple[str, str], text: str) -> None:
    """An indented line is a command, so it has to work when pasted."""
    console = _console(stderr=True)
    width = console.width if console.is_terminal else ENDLESS
    first, *rest = text.split("\n")
    console.print(Text.assemble(mark, typed(first)), soft_wrap=not console.is_terminal)
    for line in rest:
        if line.startswith("  "):
            for part in in_shell_lines(line[2:], width - 2):
                console.print(typed(f"  {part}"), soft_wrap=True)
        else:
            console.print(typed(line), soft_wrap=not console.is_terminal)


def print_bug(error: Exception) -> None:
    """Show where the pipeline's own code broke while it was imported."""
    around = ("importlib", str(Path(__file__).parents[1]))
    trace = error.__traceback__
    while trace and any(part in trace.tb_frame.f_code.co_filename for part in around):
        trace = trace.tb_next
    print_error("the pipeline cannot be imported\n")
    print("".join(traceback.format_exception(type(error), error, trace)), end="", file=sys.stderr)


def _console(*, stderr: bool = False) -> Console:
    return Console(stderr=stderr, highlight=False, markup=False, emoji=False)


def width_here() -> int:
    """How wide a page may be. What does not go to a terminal has no edge."""
    return _console().width if sys.stdout.isatty() else ENDLESS


def describe_plan(name: str, ids: Sequence[str], settings: Settings) -> list[Text]:
    """What a run would do. The settings are named as `--set` names them, without those that keep their default."""
    tables: dict[str, list[str]] = {}
    if settings.pipeline:
        tables["pipeline"] = [pair for key, value in settings.pipeline.items() for pair in _pairs(key, value)]
    tables["run"] = _given(settings.run, always=("at_once", "attempts", "retries"))
    for kind, named, always in (
        ("agent", settings.agents, ("harness", "model")),
        ("llm", settings.llms, ("model",)),
        ("sandbox", settings.sandboxes, ("use",)),
        ("provider", settings.providers, ("use",)),
    ):
        for key, table in named.items():
            tables[f"{kind}.{key}"] = _given(table, always=always)
    if trials := _given(settings.trials):
        tables["trials"] = trials

    width = min(_console().width, READABLE)
    room = width - max(map(len, tables)) - 3
    first = [Text(clean(id)) for id in ids[:20]] + ([Text(f"and {len(ids) - 20} more")] if ids[20:] else [])
    pairs = [
        (Text(key, "cyan"), Text("\n").join(flow([Text(pair) for pair in given], room)))
        for key, given in tables.items()
    ]
    title = Text.assemble((name, "bold"), (f"   {many(len(ids), 'item')}", "dim"))
    return [title, Text(), *flow(first, width), *([Text()] if first else []), *in_columns(*pairs, width=width)]


def _given(table: Any, *, always: Collection[str] = ()) -> list[str]:
    """The values of a settings table that are not the built-in ones, and those that `always` names."""
    pairs = []
    for part in dataclasses.fields(table):
        value = getattr(table, part.name)
        if part.name == "model" and table.provider:
            value = f"{table.provider}:{value}"
        default = part.default_factory() if callable(part.default_factory) else part.default
        if part.name in always or (value != default and part.name not in ("name", "provider")):
            pairs += _pairs(part.name, value)
    return pairs


def _pairs(key: str, value: Any) -> list[str]:
    """A setting, or each one in a table, as `--set` takes them. It cannot name one with a dot in its own name."""
    if isinstance(value, Mapping) and value and not any("." in name for name in value):
        return [pair for name, each in value.items() for pair in _pairs(f"{key}.{name}", each)]
    return [f"{key} = {as_json(value)}"]


def describe_run(record: Record, phase: Phase, state: RunState, stages: Stages | None = None) -> list[Text]:
    """The page of a run, how it stands, and what one can do about it. With its `stages`, the page is their graph."""
    returned = {item.id: record.value(item.id) for item in state.items.values() if item.status == "done"}
    now, width = time.time(), width_here()
    height = max(_console().height, 40) if sys.stdout.isatty() else None
    if stages:
        page = graph_page(state, stages.read(state.items), now, width)
    else:
        page = final_page(state, returned, now, width, height)
    lines = [Text(), *page, Text()]

    if state.started_at:
        lines += map(Text, wrap(_started(state, state.started_at), min(width, READABLE) if height else width))
    left = count_left(state)
    if phase == "died":
        lines.append(Text("The process of this run died. The record keeps what was finished.", "red"))
        if any(item.cut_off for item in state.items.values()):
            hours = SandboxSettings.lifetime_s / 3600
            left_behind = "A sandbox that it left behind stops by itself when its `lifetime_s` is over, which is "
            left_behind += f"{hours:g} hours if the settings do not say otherwise."
            lines += map(Text, wrap(left_behind, min(width, READABLE) if height else width))
    elif phase == "ended" and left and state.provider_down:
        why = f"{no_more(state)}\n{many(left, 'item')} {'is' if left == 1 else 'are'} left."
        lines += [Text(line, "yellow") for line in wrap(why, min(width, READABLE) if height else width)]
    elif phase == "ended" and left:
        lines.append(Text(f"The run was stopped, and {many(left, 'item')} {'is' if left == 1 else 'are'} left."))
    if state.count("done"):
        lines.append(Text(f"The results are in {path_here(record.path / 'results')}/"))
    return [*lines, *([Text()] if lines[-1] else []), *_next(record, phase, state, width, graph=bool(stages))]


def _started(state: RunState, at: float) -> str:
    """When the last run started, and which models have worked."""
    who = {clean(model): f" ({', '.join(map(clean, agents))})" for model, agents in state.models.items()}
    models = [f"{model}{agents if len(who) > 1 else ''}" for model, agents in who.items()]
    if state.last_run(at):
        return f"Resumed {when(at)}{'. All runs together used ' if models else ''}{', '.join(models)}"
    return f"Started {when(at)}{' with ' if models else ''}{', '.join(models)}"


def count_left(state: RunState) -> int:
    """How many items still wait that the last run was for."""
    return sum(state.items[id].status == "waiting" for id in asked_for(state))


def _next(record: Record, phase: Phase, state: RunState, width: int, *, graph: bool) -> list[Text]:
    ids = {status: [id for id in asked_for(state) if state.items[id].status == status] for status in MARKS}
    here = path_here(record.path)
    offers = [("Follow the run", f"minicomb watch {here}")] if phase == "live" else []
    if stopped := ids["rejected"] + ids["failed"]:
        offers.append((f"See what stopped {clean(stopped[0])}", f"minicomb show {here} {as_argument(stopped[0])}"))
    elif done := ids["done"]:
        offers.append((f"See how {clean(done[0])} went", f"minicomb show {here} {as_argument(done[0])}"))
    if len(state.items) > 1 and not graph:
        offers.append(("See the run as a graph", f"minicomb show {here} --graph"))
    if phase != "live" and (ids["waiting"] or ids["failed"]):
        does = ["Go on with what is left"] if ids["waiting"] else []
        does += ["and try what failed again" if does else "Try what failed again"] if ids["failed"] else []
        offers.append((", ".join(does), to_resume(record, state)))
    if phase != "live":
        offers += _run_again(record, state)
    return offered(offers, width)


def describe_resumed(record: Record, state: RunState, command: Command) -> list[Text]:
    """What `command` would do in a record that has a run already, and how to run more than that. `state` is the one
    just after its start."""
    offers = offered(_run_again(record, state, command), width_here())
    return [*goes_on(state), *([Text(), *offers] if offers else [])]


def _run_again(record: Record, state: RunState, command: Command | None = None) -> list[tuple[str, str]]:
    """The commands for items that ended and that a run leaves as they are, for `command` or else for the last run."""
    ids = {status: [id for id in asked_for(state) if state.items[id].status == status] for status in MARKS}
    offers = []
    if ids["rejected"]:
        does = "Also try what was rejected again" if ids["waiting"] or ids["failed"] else "Try what was rejected again"
        offers.append((does, to_resume(record, state, "--again", "rejected", command=command)))
    changed = [id for id in ids["done"] if id in state.plan.changed]
    named = ids["done"] if state.only and not state.plan.items else []
    if changed or named:
        does = "Run again what has changed since it was done" if changed else "Run again what is done already"
        only = [option for id in changed or named for option in only_option(id)]
        offers.append((does, _again(record, "--redo", state.pipeline, *only, command=command)))
    return offers


def to_resume(record: Record, state: RunState, *options: str, command: Command | None = None) -> str:
    """The command that goes on with a run, and starts only what the last one was for."""
    return _again(record, *(option for id in state.only for option in only_option(id)), *options, command=command)


def _again(record: Record, *options: str, command: Command | None = None) -> str:
    """The command that goes on with a run, as `command` or else the last one began it."""
    command = command or record.command
    if command is None:
        return shlex.join(["minicomb", "run", "...", *options])
    if Path(command.folder) == Path.cwd():
        start = shlex.join(["minicomb", *command.arguments, "--out"])
        return f"{start} {path_here(record.path)} {shlex.join(options)}".rstrip()
    whole = shlex.join(["minicomb", *command.arguments, "--out", str(record.path.resolve()), *options])
    return f"cd {shlex.quote(command.folder)} && {whole}"


def describe_item(record: Record, phase: Phase, state: RunState, id: str, parts: Sequence[Part]) -> list[Text]:
    """How an item went: its attempts, what stopped it, what it returned and where its files are."""
    item, saved = state.items[id], record.item(id, state)
    width, now = width_here(), time.time()

    facts: list[tuple[str, str | Text]] = []
    if saved.value is not None:
        value = as_json(saved.value)
        facts.append(("returned", _whole(value if len(value) <= 60 else as_json(saved.value, indent=2))))
    if len(spent := spent_by_agent(parts)) > 1:
        each = [Text(f"{clean(agent)} {cost(what)}") for agent, what in spent.items()]
        facts.append(("cost", Text("\n").join(flow(each, min(width, READABLE) - 15))))
    if saved.results:
        facts.append(("results", _whole(f"{path_here(saved.results.path)}/")))
    facts.append(("files", _whole(f"{path_here(saved.workspace.path)}/")))
    if left := last_attempt(record, item):
        facts.append(("last attempt", _whole(f"{path_here(left)}/")))
    below = in_columns(*((Text(name, "cyan"), fact) for name, fact in facts), width=width)

    here = f"{path_here(record.path)} {as_argument(id)}"
    offers = [("Follow it", f"minicomb watch {here}")] if item.status == "running" else []
    if numbers := [part.number for part in parts if part.number]:
        offers.append((f"See all that happened in row {numbers[-1]}", f"minicomb show {here} {numbers[-1]}"))
    if phase != "live" and item.status in ("rejected", "failed", "waiting"):
        options = ["--again", "rejected"] if item.status == "rejected" else []
        offers.append(("Try it again", _again(record, *options, *only_option(id))))
    below += [Text(), *offered(offers, width)] if offers else []

    page = item_page(item, parts, now, width)
    if sys.stdout.isatty():
        room = max(_console().height, 40) - len(below) - 2
        for lines in (12, 8, 6, 4):
            if len(page) <= room:
                break
            page = item_page(item, parts, now, width, lines=lines)
    return [Text(), *page, *below]


def last_attempt(record: Record, item: ItemState) -> Path | None:
    """The files that a loop left which has not passed, for an item that is not done."""
    calls = record.saved_calls(item.id) if item.status != "done" else []
    return next((call.files.path for call in reversed(calls) if call.attempts is not None), None)


def describe_part(record: Record, state: RunState, id: str, parts: Sequence[Part], number: str) -> list[Text]:
    """What happened in one attempt, or in another part with a number, and where to read more."""
    part = numbered(id, parts, number)
    width = width_here()
    kept = kept_of(record, id, part, parts)
    facts = [("started", when(part.started_at))]
    facts += [(name, f"{path_here(path)}{'/' if path.is_dir() else ''}") for name, path in kept]
    below = in_columns(*((Text(name, "cyan"), _whole(fact)) for name, fact in facts), width=width)
    if part.attempt and part.ended_at and "files" not in dict(kept):
        below.append(Text("The record has no files of this attempt, only of the last one whose turn ended.", "dim"))
    return [Text(), *part_page(state.items[id], part, time.time(), width), *below]


def numbered(id: str, parts: Sequence[Part], number: str) -> Part:
    """The part with that number. Raise `MinicombError` if there is none."""
    part = next((part for part in parts if str(part.number) == number and part.number), None)
    if part is None:
        count = sum(part.number > 0 for part in parts)
        raise MinicombError(
            f"{id} has no attempt {number}; " + (f"the last is {count}" if count else "it has none yet")
        )
    return part


def kept_of(record: Record, id: str, part: Part, parts: Sequence[Part]) -> list[tuple[str, Path]]:
    """What the record keeps of a part: the files that an attempt left, what minicomb told the agents of its call and
    what they replied, their sessions, and the trials of a `solve`. Each time a loop is saved, that replaces what was
    saved before, so there are files only of the last attempt whose turn ended."""
    calls = {call.folder.name: call for call in record.saved_calls(id)}
    kept = []
    if part.attempt and (own := calls.get(part.saved)) and (own.outcome == "done" or own.attempts is not None):
        kept.append(("files", own.files.path))
    if part.call:
        same = [other for other in parts if (other.run, other.step, other.call) == (part.run, part.step, part.call)]
        for folder in [calls[other.saved].folder for other in same if other.saved in calls]:
            kept += [("messages", folder / "chat.json"), ("sessions", folder / "sessions")]
    kept += [("trials", record.path / folder) for turn in part.turns for folder in turn.folders]
    return [(name, path) for name, path in kept if path.exists()]


def _whole(text: str) -> Text:
    """A cell that is not wrapped, for what someone may copy."""
    return Text(text, no_wrap=True, overflow="ignore")
