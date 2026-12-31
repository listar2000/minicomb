"""What the commands print, apart from the page of a run. Nothing that someone may copy is ever cut: a path, an ID or a
command."""

from __future__ import annotations

import dataclasses
import io
import sys
import time
import traceback
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from rich.console import Console, RenderableType
from rich.text import Text

from minicomb.cli.graph_page import graph_page
from minicomb.cli.item_page import files_in_short, item_page, made_by, part_page, short_ids
from minicomb.cli.run_page import IN_ORDER, all_runs_page, final_page, left_alone, no_more
from minicomb.cli.text import (
    ENDLESS,
    READABLE,
    as_json,
    clean,
    flow,
    in_columns,
    in_shell_lines,
    listed,
    many,
    paragraphs,
    path_here,
    typed,
    whole,
)
from minicomb.engine.events import RunState
from minicomb.engine.kept import Machine
from minicomb.engine.names import to_paste, when_started
from minicomb.engine.parts import Part, Parts
from minicomb.engine.record import CALLS, LAST_ATTEMPT, OUTPUT, WORKSPACE, Record
from minicomb.engine.stages import Stages
from minicomb.errors import MinicombError, SettingsError
from minicomb.settings import SandboxSettings, Settings

type Phase = Literal["live", "ended", "died"]
"""How a run stands. One that died did not write its end."""


def print_all(*parts: RenderableType, stderr: bool = False) -> None:
    """Print lines. The terminal wraps one that is too long, so it can still be copied."""
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")  # Not every encoding has our marks, or what an agent writes.
    for part in parts:
        _console(stderr=stderr).print(part, soft_wrap=True)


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
    # With FORCE_COLOR, as many CI systems set it, rich takes any output for a terminal.
    in_terminal = (sys.stderr if stderr else sys.stdout).isatty()
    return Console(
        stderr=stderr, highlight=False, markup=False, emoji=False, force_terminal=None if in_terminal else False
    )


def width_here() -> int:
    """How wide a page may be. What does not go to a terminal has no edge."""
    return _console().width if sys.stdout.isatty() else ENDLESS


def describe_plan(name: str, items: int, settings: Settings) -> list[Text]:
    """What a run would do, with its settings as `--set` names them."""
    tables: dict[str, list[str]] = {}
    if settings.pipeline:
        tables["pipeline"] = [pair for key, value in settings.pipeline.items() for pair in _pairs(key, value)]
    tables["run"] = _values(settings.run)
    for kind, named in (
        ("agent", settings.agents),
        ("llm", settings.llms),
        ("decider", settings.deciders),
        ("sandbox", settings.sandboxes),
        ("provider", settings.providers),
        ("service", settings.services),
    ):
        for key, table in named.items():
            tables[f"{kind}.{key}"] = _values(table)

    width = min(_console().width, READABLE)
    room = width - max(map(len, tables)) - 3
    pairs = [
        (Text(key, "cyan"), Text("\n").join(flow([Text(pair) for pair in given], room)))
        for key, given in tables.items()
    ]
    title = Text.assemble((name, "bold"), (f"   {many(items, 'item')}", "dim"))
    return [title, Text(), *in_columns(*pairs, width=width)]


def _values(table: Any) -> list[str]:
    """All values of a settings table, also the built-in ones, but none that is empty."""
    values = {part.name: getattr(table, part.name) for part in dataclasses.fields(table)}
    values.pop("name", None)
    if provider := values.pop("provider", ""):
        values["model"] = f"{provider}:{values['model']}"
    return [pair for key, value in values.items() if value not in (None, "", (), {}) for pair in _pairs(key, value)]


def _pairs(key: str, value: Any) -> list[str]:
    """A setting, or each one in a table, as `--set` takes them. It cannot name one with a dot in its own name."""
    if isinstance(value, Mapping) and value and not any("." in name for name in value):
        return [pair for name, each in value.items() for pair in _pairs(f"{key}.{name}", each)]
    return [f"{key} = {as_json(value)}"]


def describe_run(record: Record, phase: Phase, state: RunState, stages: Stages | None = None) -> list[Text]:
    """The page of a run, and what went wrong with the run itself. With its `stages`, the page is their graph."""
    name, now, width = record.path.name, time.time(), width_here()
    if stages:
        page = graph_page(state, stages.read(state.items), name, now, width)
    else:
        page = final_page(state, name, now, width)
    notes = left_alone(state)
    if phase == "died":
        notes.append(Text("The process of this run died. The record keeps what was finished.", "red"))
    elif phase == "ended" and state.no_more:
        notes += [Text(line, "yellow") for line in paragraphs(no_more(state), width)]
    if phase != "live" and state.machines:
        notes += map(Text, paragraphs(_left_behind(record, state.machines), width))
    first = next((item.id for status in IN_ORDER for item in state.items.values() if item.status == status), "")
    lines = [Text(), *page, *([Text(), *notes] if notes else [])]
    return lines if stages or not first else [*lines, Text(), _more("One item", record, first)]


def describe_runs(records: Path) -> list[Text]:
    """All runs in this folder of records, the last one first."""
    started = when_started(records)
    if not started:
        raise SettingsError(f"there is no run in {records}")
    runs: list[tuple[str, float | None, RunState | None]] = []
    for run in sorted(started, key=lambda run: started[run] or 0, reverse=True):
        try:
            state = Record(run).totals()
        except SettingsError:  # Another version wrote it.
            state = None
        runs.append((run.name, started[run], state))
    return [Text(), *all_runs_page(runs, time.time(), width_here())]


def _more(what: str, record: Record, *of_it: str) -> Text:
    """How to get from a page to one that has more about a part of it. No page offers any other command."""
    return Text(f"{what}:  {to_paste('show', record.path, *of_it)}", "dim")


def _left_behind(record: Record, machines: Mapping[str, Mapping[str, Machine]]) -> str:
    """The sandboxes that nobody has stopped, so that a person can do it."""
    told = [f"{id} of {clean(item)}, at {m.use}" for item, some in machines.items() for id, m in some.items()]
    show = to_paste("show", record.path, record.path.name, "--json")
    resume = to_paste("resume", record.path, record.path.name)
    more = f"; and {len(told) - 10} more, which `{show}` names" if told[10:] else ""
    hours = SandboxSettings.lifetime_s / 3600
    return (
        f"These sandboxes may still run: {'; '.join(told[:10])}{more}. `{resume}` stops them. "
        "Otherwise each stops by itself when its `lifetime_s` is over, which is "
        f"{hours:g} hours if the settings do not say otherwise."
    )


def describe_item(record: Record, state: RunState, history: Parts, *, taken: bool = False) -> list[Text]:
    """How an item went: what it returned, where its files are, and what happened in each step. If another command has
    `taken` it since then, its folders are not named, because they have what that one made."""
    id, parts = history.id, history.parts
    item, folders = state.items[id], {} if taken else record.folders(id)
    facts: list[tuple[str, str | Text]] = [("run", record.path.name)]
    if item.input:
        facts.append(("input", clean(item.input)))
    if (value := item.ended.get("value")) is not None:
        pairs = value.items() if isinstance(value, dict) else ()
        told = ", ".join(f"{clean(str(name))}: {as_json(each)}" for name, each in pairs)
        facts.append(("result", told or as_json(value)))
    for name, place in (("output", OUTPUT), ("files", WORKSPACE), ("last attempt", LAST_ATTEMPT)):
        if place in folders:
            facts.append((name, whole(f"{path_here(folders[place])}/")))
    if taken:
        facts.append(("files", "another command has taken the item since then"))
    for step, names in history.put_back.items():
        facts.append(("put back", f"{listed(names)}, because {clean(step)} changed what its `writes` does not cover"))

    page = item_page(item, parts, time.time(), width_here(), versions=history.versions, facts=facts)
    numbers = [part.number for part in parts if part.number]
    failed = [part.number for part in parts if part.number and part.status in ("rejected", "failed")]
    more = [Text(), _more("One attempt", record, id, str((failed or numbers)[-1]))] if numbers else []
    return [Text(), *page, *more]


def describe_part(record: Record, state: RunState, history: Parts, number: str) -> list[Text]:
    """What happened in one attempt, or in another part with a number, and where all of it is kept."""
    part = numbered(history, number)
    facts: list[tuple[str, str | Text]] = []
    short = short_ids(history.versions)
    for version in (version for version in history.versions if version.part is part):
        by = "" if made_by(version) == made_by(part) else f"{made_by(version)}   "
        facts.append(("version", Text(f"{short[version.id]}   {by}") + files_in_short(version.files, 20)))
    for name, path in kept_of(record, history, part):
        facts.append((name, whole(f"{path_here(path)}{'/' if path.is_dir() else ''}")))
    return [Text(), *part_page(state.items[history.id], part, time.time(), width_here(), facts=facts)]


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
    and what services wrote."""
    own = record.folder(history.id)
    kept = []
    if part.call:
        same = [
            other for other in history.parts if (other.run, other.step, other.call) == (part.run, part.step, part.call)
        ]
        for folder in [own / CALLS / other.saved for other in same if other.saved]:
            kept += [("messages", folder / "messages.json"), ("sessions", folder / "sessions")]
    kept += [("service", own / folder) for reply in part.replies for folder in reply.folders]
    return [(name, path) for name, path in kept if path.exists()]
