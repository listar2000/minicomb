"""What the commands print, apart from the display. Nothing that someone may copy is ever cut: a path, an ID, a reason
or a command."""

from __future__ import annotations

import dataclasses
import io
import json
import shlex
import sys
import time
import traceback
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from rich.console import Console, RenderableType
from rich.text import Text

from minicomb.cli.display import MARKS, WIDEST, clean, cost, duration, flow, many, tokens
from minicomb.engine.events import ItemState, RunState, StepSum
from minicomb.engine.record import ItemRecord, Record
from minicomb.settings import Settings

type Phase = Literal["live", "ended", "died"]
"""How a run stands. One that died did not write its end."""


def print_all(*parts: RenderableType) -> None:
    """Print the display's drawing, or lines. The terminal wraps a line that is too long, so it can still be copied."""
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


def typed(text: str) -> Text:
    """Colour what is typed as it stands. The rest stands for something else."""
    colored = Text(text)
    colored.highlight_regex(r"\bminicomb [a-z]+|--[a-z-]+( rejected)?", "bold cyan")
    return colored


def _whole(text: str) -> Text:
    """A cell that is not wrapped, for what someone may copy."""
    return Text(text, no_wrap=True, overflow="ignore")


def in_columns(*rows: Sequence[str | Text], right: Collection[int] = ()) -> list[Text]:
    """Rows of cells that line up, and an empty line for a row without cells. The columns in `right` line up there.

    The last cell of a row is wrapped beside the others, or below them when they leave it too little room.
    """
    console = _console()
    table = [[Text(cell) if isinstance(cell, str) else cell for cell in row] for row in rows]
    widths = [max(cell.cell_len for cell in column) for column in zip(*filter(None, table), strict=True)]
    indent = sum(widths[:-1]) + 3 * len(widths[:-1])
    below = console.width - indent < min(widths[-1], 24)
    if below:
        indent = 4

    lines = []
    for row in table:
        cells = []
        for number, (cell, width) in enumerate(zip(row, widths, strict=False)):
            space = " " * (width - cell.cell_len)
            cells.append(Text(space) + cell if number in right else cell + space)
        start = Text("   ").join([*cells[:-1], Text()])
        last = cells[-1] if cells else Text()
        last.rstrip()  # Otherwise a short cell would be cut in the space behind it.
        if below and last:
            lines.append(start)
            start = Text(" " * indent)
        first, *others = last.wrap(console, console.width - indent) or [Text()]
        lines += [start + first, *(Text(" " * indent) + other for other in others)]
    for line in lines:
        line.rstrip()
    return lines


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

    width = min(_console().width, WIDEST)
    room = width - max(map(len, tables)) - 3
    first = [Text(clean(id)) for id in ids[:20]] + ([Text(f"and {len(ids) - 20} more")] if ids[20:] else [])
    pairs = [
        (Text(key, "cyan"), Text("\n").join(flow([Text(pair) for pair in given], room)))
        for key, given in tables.items()
    ]
    title = Text.assemble((name, "bold"), (f"   {many(len(ids), 'item')}", "dim"))
    return [title, Text(), *flow(first, width), Text(), *in_columns(*pairs)]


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


def _json(value: Any, *, indent: int | None = None) -> str:
    """A value as JSON. An agent may have written the text in it, so nothing in it can change the terminal."""
    text = json.dumps(value, ensure_ascii=False, indent=indent, default=str)
    return "".join(c if c.isprintable() or c == "\n" else json.dumps(c)[1:-1] for c in text)


def describe_done(record: Record, state: RunState) -> list[Text]:
    """The items that are done, and what the pipeline returned for each. A value that is too long for its line is cut,
    because `describe_item` has all of it."""
    rows = []
    for item in state.items.values():
        if item.status == "done":
            value = record.value(item.id)
            rows.append(
                (
                    Text.assemble(MARKS["done"], " ", (clean(item.id), "bold")),
                    duration((item.ended_at or 0) - (item.started_at or 0)),
                    cost(item.cost_usd, some_unknown=item.some_cost_unknown),
                    Text("" if value is None else _json(value), no_wrap=True, overflow="ellipsis"),
                )
            )
    return in_columns(*rows, right=(1, 2)) if rows else []


def describe_item(item: ItemRecord, state: ItemState, steps: Mapping[str, StepSum]) -> list[Text]:
    """How an item ended, its steps, its problems, what it returned and where its files are."""
    mark, style = MARKS[state.status]
    name = Text.assemble((mark, style), " ", (clean(item.id), "bold"))
    title = in_columns((name, Text(state.status, style), clean(state.reason or "")))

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
                Text(cost(step.cost_usd, some_unknown=step.some_cost_unknown) if spent else ""),
            ]
        )

    facts: list[tuple[str, str | Text]] = []
    told = len(item.problems) == 1 and (state.reason or "").endswith(item.problems)  # As the reason of a loop does.
    facts += [("problem", clean(problem)) for problem in item.problems if not told]
    if item.value is not None:
        value = _json(item.value)
        facts.append(("returned", _whole(value if len(value) <= 60 else _json(item.value, indent=2))))
    if item.results:
        facts.append(("results", _whole(f"{_name_of(item.results.path)}/")))
    facts.append(("files", _whole(f"{_name_of(item.workspace.path)}/")))
    last = item.calls[-1] if item.calls else None
    if state.status == "rejected" and last and last.outcome == "rejected" and last.name.endswith(".work"):
        facts.append(("last attempt", _whole(f"{_name_of(last.files.path)}/")))
    below = in_columns(*((Text(name, "cyan"), fact) for name, fact in facts))
    return [*title, Text(), *in_columns(*rows, right=(1, 2, 3, 4)), Text(), *below]


def describe_next(record: Path, phase: Phase, state: RunState) -> list[Text]:
    """What one can do after a run."""
    show = f"minicomb show {_name_of(record)}"
    ended = {status: [item.id for item in state.items.values() if item.status == status] for status in MARKS}
    rows = []
    if phase == "live":
        rows.append((typed(f"minicomb watch {_name_of(record)}"), "follow the run, which goes on"))
    if stopped := ended["rejected"] + ended["failed"]:
        rows.append((typed(f"{show} {_as_argument(stopped[0])}"), "what stopped it"))
    elif ended["done"]:
        rows.append((typed(f"{show} {_as_argument(ended['done'][0])}"), "its steps, its files and what it returned"))
    if phase != "live" and ended["rejected"]:
        which = "rejected and failed" if ended["failed"] else "rejected"
        rows.append((typed("minicomb run ... --again rejected"), f"run the {which} items again"))
    elif phase != "live" and ended["failed"]:
        rows.append((typed("minicomb run ..."), "the same command runs the failed items again"))
    died = [Text(), Text("This run died before it could end. What it had saved is kept.")] if phase == "died" else []
    return [*died, *([Text(), *in_columns(*rows)] if rows else [])]


def _name_of(path: Path) -> str:
    """A path as one would type it here."""
    path = path.absolute()
    return shlex.quote(str(path.relative_to(Path.cwd()) if path.is_relative_to(Path.cwd()) else path))


def _as_argument(id: str) -> str:
    return f"-- {shlex.quote(id)}" if id.startswith("-") else shlex.quote(id)
