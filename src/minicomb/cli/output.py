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

from minicomb.cli.run_page import final_page
from minicomb.cli.text import (
    ENDLESS,
    MARKS,
    READABLE,
    as_argument,
    as_json,
    clean,
    cost,
    duration,
    flow,
    in_columns,
    many,
    path_here,
    tokens,
    typed,
)
from minicomb.engine.events import ItemState, RunState, StepSum
from minicomb.engine.record import ItemRecord, Record
from minicomb.settings import Settings

type Phase = Literal["live", "ended", "died"]
"""How a run stands. One that died did not write its end."""


def print_all(*parts: RenderableType) -> None:
    """Print lines. The terminal wraps one that is too long, so it can still be copied."""
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")  # Not every encoding has our marks, or what an agent writes.
    for part in parts:
        _console().print(part, soft_wrap=True)


def print_error(text: str) -> None:
    console = _console(stderr=True)
    console.print(Text.assemble(("error: ", "bold red"), typed(text)), soft_wrap=not console.is_terminal)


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

    width = min(_console().width, READABLE)
    room = width - max(map(len, tables)) - 3
    first = [Text(clean(id)) for id in ids[:20]] + ([Text(f"and {len(ids) - 20} more")] if ids[20:] else [])
    pairs = [
        (Text(key, "cyan"), Text("\n").join(flow([Text(pair) for pair in given], room)))
        for key, given in tables.items()
    ]
    title = Text.assemble((name, "bold"), (f"   {many(len(ids), 'item')}", "dim"))
    return [title, Text(), *flow(first, width), Text(), *in_columns(*pairs, width=width)]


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
    return f"{key} = {as_json(value)}"


def describe_run(record: Record, phase: Phase, state: RunState) -> list[Text]:
    """The page of a run, how it stands, and what one can do about it."""
    returned = {item.id: record.value(item.id) for item in state.items.values() if item.status == "done"}
    width = width_here()
    height = max(_console().height, 40) if sys.stdout.isatty() else None
    lines = [Text(), *final_page(state, returned, time.time(), width, height), Text()]

    left = sum(state.items[id].status == "waiting" for id in asked_for(state))
    if phase == "died":
        lines.append(Text("The process of this run died. The record keeps what was finished.", "red"))
    elif phase == "ended" and left:
        lines.append(Text(f"The run was stopped, and {many(left, 'item')} {'is' if left == 1 else 'are'} left."))
    if state.count("done"):
        lines.append(Text(f"The results are in {path_here(record.path / 'results')}/"))
    return [*lines, *([Text()] if lines[-1] else []), *_next(record, phase, state, width)]


def asked_for(state: RunState) -> Sequence[str]:
    """The items that the last run was for. Others in the record may wait, but nobody asked for them."""
    return state.only or tuple(state.items)


def _next(record: Record, phase: Phase, state: RunState, width: int) -> list[Text]:
    ids = {status: [id for id in asked_for(state) if state.items[id].status == status] for status in MARKS}
    only = [option for id in state.only for option in _only(id)]
    here = path_here(record.path)
    rows = []
    if phase == "live":
        rows.append((typed(f"minicomb watch {here}"), "follow the run"))
    if stopped := ids["rejected"] + ids["failed"]:
        rows.append((typed(f"minicomb show {here} {as_argument(stopped[0])}"), "what stopped it"))
    elif ids["done"]:
        rows.append((typed(f"minicomb show {here} {as_argument(ids['done'][0])}"), "its steps and its files"))
    if phase != "live" and (ids["waiting"] or ids["failed"]):
        does = ["go on with what is left"] if ids["waiting"] else []
        does += ["try what failed again"] if ids["failed"] else []
        rows.append((typed(_again(record, *only)), ", and ".join(does)))
    if phase != "live" and ids["rejected"]:
        rest = ids["waiting"] or ids["failed"]
        rows.append(
            (
                typed(_again(record, *only, "--again", "rejected")),
                f"{'the same, and ' if rest else ''}try what was rejected again",
            )
        )
    return in_columns(*rows, width=width) if rows else []


def _only(id: str) -> Sequence[str]:
    return [f"--only={id}"] if id.startswith("-") else ["--only", id]


def _again(record: Record, *options: str) -> str:
    """The command that goes on with a run."""
    command = record.command
    if command is None:
        return shlex.join(["minicomb", "run", "...", *options])
    path = record.path.absolute()
    if Path(command.folder) == Path.cwd():
        return (
            shlex.join(["minicomb", *command.arguments, "--out"]) + f" {path_here(path)} {shlex.join(options)}".rstrip()
        )
    whole = shlex.join(["minicomb", *command.arguments, "--out", str(path), *options])
    return f"cd {shlex.quote(command.folder)} && {whole}"


def describe_item(item: ItemRecord, state: ItemState, steps: Mapping[str, StepSum]) -> list[Text]:
    """How an item ended, its steps, its problems, what it returned and where its files are."""
    width = _console().width
    mark, style = MARKS[state.status]
    name = Text.assemble((mark, style), " ", (clean(item.id), "bold"))
    title = in_columns((name, Text(state.status, style), clean(state.reason or "")), width=width)

    rows = [[Text(name, "dim") for name in ("  step", "time", "attempts", "tokens", "cost")]]
    for path, step in steps.items():
        *outer, name = path.split("/")
        now = time.time() - step.started_at if step.status == "running" else 0
        spent = step.tokens or step.cost_usd or step.some_cost_unknown
        rows.append(
            [
                Text.assemble(MARKS[step.status], " ", "  " * len(outer), clean(name)),
                Text(duration(step.seconds + now)),
                Text(str(step.attempts or "")),
                Text(tokens(step.tokens) if step.tokens else ""),
                Text(cost(step) if spent else ""),
            ]
        )

    facts: list[tuple[str, str | Text]] = []
    told = len(item.problems) == 1 and (state.reason or "").endswith(item.problems)  # As the reason of a loop does.
    facts += [("problem", clean(problem)) for problem in item.problems if not told]
    if item.value is not None:
        value = as_json(item.value)
        facts.append(("returned", _whole(value if len(value) <= 60 else as_json(item.value, indent=2))))
    if item.results:
        facts.append(("results", _whole(f"{path_here(item.results.path)}/")))
    facts.append(("files", _whole(f"{path_here(item.workspace.path)}/")))
    last = item.calls[-1] if item.calls else None
    if state.status == "rejected" and last and last.outcome == "rejected" and last.name.endswith(".work"):
        facts.append(("last attempt", _whole(f"{path_here(last.files.path)}/")))
    below = in_columns(*((Text(name, "cyan"), fact) for name, fact in facts), width=width)
    return [*title, Text(), *in_columns(*rows, width=width, right=(1, 2, 3, 4)), Text(), *below]


def _whole(text: str) -> Text:
    """A cell that is not wrapped, for what someone may copy."""
    return Text(text, no_wrap=True, overflow="ignore")
