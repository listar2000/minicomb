"""What the commands print, apart from the page of a run. Nothing that someone may copy is ever cut: a path, an ID or a
command."""

from __future__ import annotations

import dataclasses
import io
import sys
import time
import traceback
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any, Literal

from rich.console import Console, RenderableType
from rich.text import Text

from minicomb.cli.graph_page import graph_page
from minicomb.cli.item_page import files_in_short, item_page, made_by, part_page, short_ids
from minicomb.cli.run_page import ENDED, IN_ORDER, all_runs_page, final_page, left_alone, no_more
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
from minicomb.engine.record.events import ItemState, RunState
from minicomb.engine.record.names import to_paste, when_started
from minicomb.engine.record.parts import Part, Parts
from minicomb.engine.record.record import CALLS, LAST_ATTEMPT, OUTPUT, WORKSPACE, Record
from minicomb.engine.record.stages import Stages
from minicomb.engine.run.pause import Pause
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
    left = _still_at_work(record, state.items)
    if phase != "live":
        left += _left_behind(record, state.items)
    notes += [Text(line) for note in left for line in paragraphs(note, width)]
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
            state = Record(run).state()
        except SettingsError:  # Another version wrote it.
            state = None
        runs.append((run.name, started[run], state))
    return [Text(), *all_runs_page(runs, time.time(), width_here())]


def _more(what: str, record: Record, *of_it: str) -> Text:
    """How to get from a page to one that has more about a part of it. No page offers any other command."""
    return Text(f"{what}:  {to_paste('show', record.path, *of_it)}", "dim")


def _left_behind(record: Record, items: Mapping[str, ItemState]) -> list[str]:
    """The sandboxes that nobody has stopped, so that a person can do it. `pause` does it without starting anything, but
    not for items that have ended."""
    notes, run = [], record.path.name
    show, hours = to_paste("show", record.path, run, "--json"), SandboxSettings.lifetime_s / 3600
    for command, ended in (("pause", False), ("resume", True)):
        left = [id for id, item in items.items() if item.kept.machines and bool(item.ended) == ended]
        told = [f"{id} of {clean(item)}, at {m.use}" for item in left for id, m in items[item].kept.machines.items()]
        more = f"; and {len(told) - 10} more, which `{show}` names" if told[10:] else ""
        stop = to_paste(command, record.path, left[0] if len(left) == 1 and not ended else run)
        if told:
            notes.append(
                f"These sandboxes may still run: {'; '.join(told[:10])}{more}. `{stop}` stops them. "
                "Otherwise each stops by itself when its `lifetime_s` is over, which is "
                f"{hours:g} hours if the settings do not say otherwise."
            )
    return notes


def _still_at_work(record: Record, items: Mapping[str, ItemState]) -> list[str]:
    """The services that a command had started when it was killed, and for which no other one waits now."""
    found: dict[tuple[str, str], dict[str, None]] = {}
    for id, item in items.items():
        for folder, resumes in item.on_their_own().items():
            then = ""
            if item.status in ("paused", "waiting"):
                then = "goes on with that work if the call and its settings are the same, or else may pay for it again"
                then = then if resumes else "starts that work again"
            found.setdefault((folder.split("/")[1], then), {})[id] = None
    notes = []
    for (name, then), ids in found.items():
        resume = to_paste("resume", record.path, next(iter(ids)) if len(ids) == 1 else record.path.name)
        notes.append(
            f"The service {name} worked for {listed({'first': [*ids], 'count': len(ids)}, 10)} when the command that "
            "started it was killed. It may still be working, and cost money until it has ended by itself."
            + (f" `{resume}` {then}." if then else "")
        )
    return notes


def describe_pause(record: Record, paused: Pause) -> tuple[list[Text], list[str]]:
    """What a pause did, and what of it did not work."""

    def who(ids: Collection[str]) -> str:
        return clean(next(iter(ids))) if len(ids) == 1 else many(len(ids), "item")

    at_rest = {id: item for id, item in paused.items.items() if item.status == "paused"}
    unsaved = {id: item.unsaved for id, item in paused.items.items() if item.unsaved}
    died = [id for id, item in at_rest.items() if id in paused.ran and item.died]
    not_saved = {*unsaved, *died, *(id for id, item in at_rest.items() if item.kept.machines)}
    saved = [id for id in at_rest if id in paused.ran and id not in not_saved]
    others = [id for id in at_rest if id not in saved]

    lines, notes = [], []
    if saved:
        has = "is saved, and no sandbox of it" if len(saved) == 1 else "are saved, and no sandbox of them"
        lines.append(Text(f"{who(saved)} {has} runs."))
    if others:
        lines.append(Text(f"{who(others)} {'is' if len(others) == 1 else 'are'} paused."))
    if cut_off := [id for id, item in at_rest.items() if item.died and id not in paused.ran]:
        go_on = "it goes" if len(cut_off) == 1 else "they go"
        lines.append(
            Text(f"The command that ran {who(cut_off)} had died, so {go_on} on from the last save before that.")
        )
    for status in ENDED:
        if ended := [id for id, item in paused.items.items() if item.status == status]:
            lines.append(Text(f"{who(ended)} ended before that: {status}."))
    if late := paused.late:
        names = listed({"first": late, "count": len(late)}, 10)
        its_command = f"the command that runs {'it' if len(late) == 1 else 'them'}"
        notes.append(f"not paused yet: {names}; {its_command} has been asked to do that")
    if taken := paused.taken:
        notes.append(f"another command has gone on with {who(taken)} since then")
    if died:
        lost = "so what came after the last save may be lost"
        notes.append(f"the command that ran {who(died)} died before the pause was complete, {lost}")
    for why in dict.fromkeys(unsaved.values()):
        ids = [id for id, told in unsaved.items() if told == why]
        notes.append(f"the last save of {who(ids)} failed, so what came after the one before is lost: {why}")
    return lines, notes + _still_at_work(record, paused.items) + _left_behind(record, paused.items)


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

    width = width_here()
    page = item_page(item, parts, time.time(), width, versions=history.versions, facts=facts)
    if left := _still_at_work(record, {id: item}):
        page += [Text(), *(Text(line) for note in left for line in paragraphs(note, width))]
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
