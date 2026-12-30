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
    listed,
    many,
    offered,
    only_option,
    path_here,
    typed,
    when,
    wrap,
)
from minicomb.cli.version_page import short_ids, version_lines
from minicomb.engine.events import RunState
from minicomb.engine.kept import Machine
from minicomb.engine.parts import Part, Parts, spent_by_agent
from minicomb.engine.record import CALLS, LAST_ATTEMPT, RESULTS, WORKSPACE, Command, Record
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
    returned = {item.id: item.ended.get("value") for item in state.items.values() if item.status == "done"}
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
    elif phase == "ended" and left and state.no_more:
        why = f"{no_more(state)}\n{many(left, 'item')} {'is' if left == 1 else 'are'} left."
        lines += [Text(line, "yellow") for line in wrap(why, min(width, READABLE) if height else width)]
    elif phase == "ended" and left:
        lines.append(Text(f"The run was stopped, and {many(left, 'item')} {'is' if left == 1 else 'are'} left."))
    if phase != "live" and (machines := state.machines):
        lines += map(Text, wrap(_left_behind(machines), min(width, READABLE) if height else width))
    if state.count("done"):
        lines.append(Text(f"The results are in {path_here(record.path / 'results')}/"))
    return [*lines, *([Text()] if lines[-1] else []), *_next(record, phase, state, width, graph=bool(stages))]


def _left_behind(machines: Mapping[str, Mapping[str, Machine]]) -> str:
    """The sandboxes that nobody has stopped, so that a person can do it."""
    told = [f"{id} of {clean(item)}, at {m.use}" for item, some in machines.items() for id, m in some.items()]
    more = f"; and {len(told) - 10} more, which `minicomb show --json` names" if told[10:] else ""
    hours = SandboxSettings.lifetime_s / 3600
    return (
        f"These sandboxes may still run: {'; '.join(told[:10])}{more}. The next run of this record stops them. "
        "Otherwise each stops by itself when its `lifetime_s` is over, which is "
        f"{hours:g} hours if the settings do not say otherwise."
    )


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


def describe_item(record: Record, phase: Phase, state: RunState, history: Parts) -> list[Text]:
    """How an item went: its attempts, what stopped it, what it returned and where its files are."""
    id, parts = history.id, history.parts
    item, value = state.items[id], state.items[id].ended.get("value")
    width, now = width_here(), time.time()

    facts: list[tuple[str, str | Text]] = []
    if value is not None:
        told = as_json(value)
        facts.append(("returned", _whole(told if len(told) <= 60 else as_json(value, indent=2))))
    if len(spent := spent_by_agent(parts)) > 1:
        each = [Text(f"{clean(agent)} {cost(what)}") for agent, what in spent.items()]
        facts.append(("cost", Text("\n").join(flow(each, min(width, READABLE) - 15))))
    for step, names in history.put_back.items():
        facts.append(("put back", f"{listed(names)}, because {clean(step)} changed what its `writes` does not cover"))
    folders = record.folders(id)
    for name, place in (("results", RESULTS), ("files", WORKSPACE), ("last attempt", LAST_ATTEMPT), ("calls", CALLS)):
        if place in folders:
            facts.append((name, _whole(f"{path_here(folders[place])}/")))
    below = in_columns(*((Text(name, "cyan"), fact) for name, fact in facts), width=width) if facts else []

    here = f"{path_here(record.path)} {as_argument(id)}"
    offers = [("Follow it", f"minicomb watch {here}")] if item.status == "running" else []
    if numbers := [part.number for part in parts if part.number]:
        offers.append((f"See all that happened in row {numbers[-1]}", f"minicomb show {here} {numbers[-1]}"))
    if history.versions:
        offers.append(("Get the files of a version", to_fetch(record, history, history.versions[-1].id)))
    if phase != "live" and item.status in ("rejected", "failed", "waiting"):
        options = ["--again", "rejected"] if item.status == "rejected" else []
        offers.append(("Try it again", _again(record, *options, *only_option(id))))
    below += [Text(), *offered(offers, width)] if offers else []

    page = item_page(item, parts, now, width, versions=history.versions)
    if sys.stdout.isatty():
        # The versions may be many, and then they are not what the problems have to make room for.
        room = max(_console().height, 40) - len(below) - 2 + len(version_lines(history.versions, width))
        for lines in (12, 8, 6, 4):
            if len(page) <= room:
                break
            page = item_page(item, parts, now, width, versions=history.versions, lines=lines)
    return [Text(), *page, *below]


def to_fetch(record: Record, history: Parts, version: str) -> str:
    """The command that brings the files of a version here."""
    here, id, short = path_here(record.path), history.id, short_ids(history.versions)[version]
    if id.startswith("-"):  # Everything after `--` is an argument.
        return f"minicomb fetch {here} --to={shlex.quote(f'{id}-{short}')} {as_argument(id)} {short}"
    return f"minicomb fetch {here} {as_argument(id)} {short} --to {shlex.quote(f'{id}-{short}')}"


def describe_part(record: Record, state: RunState, history: Parts, number: str) -> list[Text]:
    """What happened in one attempt, or in another part with a number, and where to read more."""
    part = numbered(history, number)
    width = width_here()
    kept = kept_of(record, history, part)
    facts = [("started", when(part.started_at))]
    facts += [(name, f"{path_here(path)}{'/' if path.is_dir() else ''}") for name, path in kept]
    below = in_columns(*((Text(name, "cyan"), _whole(fact)) for name, fact in facts), width=width)
    if made := [version.id for version in history.versions if version.part is part]:
        below += [Text(), *offered([("Get its files", to_fetch(record, history, made[-1]))], width)]
    return [Text(), *part_page(state.items[history.id], part, time.time(), width), *below]


def numbered(history: Parts, number: str) -> Part:
    """The part with that number. Raise `MinicombError` if there is none."""
    part = next((part for part in history.parts if str(part.number) == number and part.number), None)
    if part is None:
        count = sum(part.number > 0 for part in history.parts)
        raise MinicombError(
            f"{history.id} has no attempt {number}; " + (f"the last is {count}" if count else "it has none yet")
        )
    return part


def kept_of(record: Record, history: Parts, part: Part) -> list[tuple[str, Path]]:
    """What the record keeps of a part: what minicomb told the agents of its call and what they replied, their sessions,
    and the trials of a `solve`."""
    calls = record.path / "items" / history.id / CALLS
    kept = []
    if part.call:
        same = [
            other for other in history.parts if (other.run, other.step, other.call) == (part.run, part.step, part.call)
        ]
        for folder in [calls / other.saved for other in same if other.saved]:
            kept += [("messages", folder / "chat.json"), ("sessions", folder / "sessions")]
    kept += [("trials", record.path / folder) for turn in part.turns for folder in turn.folders]
    return [(name, path) for name, path in kept if path.exists()]


def _whole(text: str) -> Text:
    """A cell that is not wrapped, for what someone may copy."""
    return Text(text, no_wrap=True, overflow="ignore")
