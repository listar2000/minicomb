"""The page of a run: a row for each item, and the totals below them. It is made from the run state, so `run`, `watch`
and `show` all show the same. docs/cli.md describes what it looks like."""

from __future__ import annotations

import math
import re
import shlex
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import accumulate
from typing import Any

from rich.console import Console, ConsoleOptions, RenderableType, RenderResult
from rich.text import Text

from minicomb.cli.text import (
    ENDLESS,
    MARKS,
    READABLE,
    briefly,
    clean,
    cost,
    cut,
    duration,
    finding,
    first_lines,
    flow,
    in_short,
    many,
    only_option,
    pad,
    reason_of,
    those_that_stop,
    tokens,
    typed,
)
from minicomb.engine.events import ItemState, Plan, RunState, Status
from minicomb.engine.history import Spent

_RETRY = ("↻", "magenta")
_QUIET = ("◷", "yellow")
_QUIET_S = 120
"""A running item is quiet when nothing has happened in it for this long. Most tools and requests take less. Trials take
much longer, so an item that waits for the trials of a `solve` is never quiet."""
_SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
ROOM = 24
"""With fewer columns than this beside its figures, a row's text stands below it."""
_PROBLEMS = 3
"""How many problems of an item the page shows. Its own page has all of them."""
_LINES = 4
"""How many lines each of them gets when there is room."""
_SAME = 3
"""So many items that ended with the same words share one row."""
_STATUS = max(map(len, MARKS))


def render(state: RunState, *, now: float) -> RenderableType:
    """The page of a run that goes on, for any console."""
    return _Drawing(state, now)


@dataclass(frozen=True)
class _Drawing:
    state: RunState
    now: float

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        yield from live_page(self.state, self.now, options.max_width)


def live_page(state: RunState, now: float, width: int, height: int | None = None) -> list[Text]:
    """The page while the run goes on. Items that are done are only counted. With a `height`, what does not fit is left
    out, and a line says how much that is."""
    running = [item for item in state.items.values() if item.status == "running"]
    ended = [item for item in state.items.values() if item.status in ("rejected", "failed")]
    ended.sort(key=lambda item: item.ended_at or 0)
    grid = _grid([*running, *ended], now, width)
    totals = _totals(state, now, width)
    rows = 2 if grid.room < ROOM else 1
    texts = 1
    more_running = more_ended = 0
    troubled = {item.id for item in running if item.retrying or _quiet_s(item, now)}
    if height is not None:
        room = height - len(totals) - 3  # The names of the columns, and an empty line after each list.
        more_ended = _too_many([rows] * len(ended), max(room - len(running) * (rows + texts), room // 3))
        room -= (len(ended) - more_ended) * rows + bool(more_ended)
        if len(running) * (rows + texts) > room:
            texts = 0
        if len(running) * rows + len(troubled) > room:  # Not all fit, so these come first, the longest quiet on top.
            running.sort(key=lambda item: item.last_at or now if item.id in troubled else math.inf)
        more_running = _too_many([rows + (texts or item.id in troubled) for item in running], room)

    lines = [_names(grid)] if running or ended else []
    for item in running[: len(running) - more_running]:
        lines += _running(grid, item, now, below=bool(texts) or item.id in troubled)
    if more_running:
        lines.append(Text(f"  … {more_running} more running", "dim"))
    if ended:
        lines += [Text()] if running else []
        if more_ended:
            lines.append(Text(f"  … {more_ended} more rejected or failed", "dim"))
        lines += [line for item in ended[more_ended:] for line in _ended_live(grid, item, now)]
    return [*lines, *([Text()] if lines else []), *totals]


def final_page(
    state: RunState, returned: Mapping[str, Any], now: float, width: int, height: int | None = None
) -> list[Text]:
    """The page of a run that has ended, or how one stands that goes on: every item that is done or was cut off too, and
    more about those that were rejected or failed. `returned` has what the pipeline returned for each item that is
    done. With a `height`, a problem gets several lines if the page is not longer for it."""
    if height is not None:
        page = _final_page(state, returned, now, width, lines=_LINES)
        if len(page) <= height:
            return page
    return _final_page(state, returned, now, width, lines=1)


def _final_page(state: RunState, returned: Mapping[str, Any], now: float, width: int, *, lines: int) -> list[Text]:
    items = list(state.items.values())
    done = [item for item in items if item.status == "done"]
    cut_off = [item for item in items if item.cut_off]
    running = [item for item in items if item.status == "running"]
    bad = [item for status in ("rejected", "failed") for item in items if item.status == status]

    same: dict[object, list[ItemState]] = {}
    for item in bad:
        same.setdefault((item.status, item.reason, item.problems), []).append(item)
    alike = [_how_many(group) for group in same.values() if len(group) >= _SAME]
    grid = _grid([*done, *cut_off, *running, *bad], now, width, alike, lines)

    blocks = [_row(grid, item, now, "" if (value := returned[item.id]) is None else briefly(value)) for item in done]
    blocks += [_row(grid, item, now, cut_off_at(item)) for item in cut_off]
    blocks += [_running(grid, item, now, below=True) for item in running]
    for group in same.values():
        if len(group) < _SAME:
            blocks += [_with_reason(grid, item, now) for item in group]
        else:
            blocks.append(_ended_alike(grid, group, now))

    page = [_names(grid)] if blocks else []
    before: list[Text] = [Text()]
    for block in blocks:
        if len(before) > 1 or (len(block) > 1 and before != [Text()]):
            page.append(Text())  # An item of several lines stands apart.
        page += block
        before = block
    return [*page, *([Text()] if page else []), *_totals(state, now, width)]


# The rows


@dataclass(frozen=True)
class _Grid:
    """The widths of the columns."""

    page: int
    ids: int
    times: int
    costs: int
    workers: int = 0
    """The one of who works at a running item, before what the last checks found."""
    lines: int = 1
    """How many lines a problem gets."""

    @property
    def room(self) -> int:
        """What is left for a row's text."""
        return self.page - (2 + self.ids + 3 + _STATUS + 3 + self.times + 3 + self.costs + 3)


def _grid(items: Sequence[ItemState], now: float, width: int, alike: Sequence[Text] = (), lines: int = 1) -> _Grid:
    def widest(texts: Iterable[str], least: str) -> int:
        return max(Text(text).cell_len for text in (*texts, least))

    width = max(width - 2, 1)  # A terminal may draw a character wider than expected, and it shows ^C at the end.
    times = widest((duration(item.seconds(now)) for item in items), "time")
    costs = widest((cost(item) for item in items), "$0.00+")
    ids = widest([clean(item.id) for item in items] + [each.plain for each in alike], "item")
    without = _Grid(width, 0, times, costs)
    ids = max(min(ids, without.room + 3), len("item"))
    workers = widest((at_work(item) for item in items if item.status == "running" and item.problems), "")
    room = without.room - ids
    return _Grid(width, ids, times, costs, min(workers, room * 3 // 5 if room >= ROOM else width // 2), lines)


def _names(grid: _Grid) -> Text:
    parts = ["  ", pad("item", grid.ids), "   ", pad("status", _STATUS), "   "]
    parts += [pad("time", grid.times, right=True), "   ", pad("cost", grid.costs, right=True)]
    line = Text.assemble(*parts)
    line.stylize("dim")
    return line


def _row(
    grid: _Grid,
    item: ItemState,
    now: float,
    text: Text | str = "",
    below: Sequence[Text] = (),
    *,
    mark: tuple[str, str] | None = None,
    id: Text | None = None,
    figures: bool = True,
) -> list[Text]:
    """An item's row. Its `text` stands below it when there is too little room beside it, and an ID that is wider than
    its column stands above the rest."""
    style = MARKS[item.status][1]
    id = id or Text(clean(item.id), "bold")
    start = Text.assemble(mark or MARKS[item.status], " ", id)
    above = [start] if id.cell_len > grid.ids else []
    row = Text.assemble(
        pad(Text() if above else start, 2 + grid.ids),
        "   ",
        pad(Text(item.status, "" if item.status == "running" else style), _STATUS),
        "   ",
        pad(duration(item.seconds(now)) if figures else "", grid.times, right=True),
        "   ",
        pad(cost(item) if figures else "", grid.costs, right=True),
    )
    if not text:
        row.rstrip()
        return [*above, row, *below]
    if grid.room < ROOM:
        return [*above, row, _indented(grid, text), *below]
    return [*above, Text.assemble(row, "   ", cut(text, grid.room)), *below]


def _indented(grid: _Grid, text: Text | str) -> Text:
    return Text("    ").append_text(cut(text, grid.page - 4))


def _running(grid: _Grid, item: ItemState, now: float, *, below: bool) -> list[Text]:
    """A row that says who works at what and what the last checks found. The line `below` it says what is done just
    now. Without that line, this stands in the row if there is nothing else to say."""
    mark = _SPINNER[int(now * 10) % len(_SPINNER)], MARKS["running"][1]
    quiet = Text()
    if item.retrying:
        mark = _RETRY
    elif seconds := _quiet_s(item, now):
        mark, quiet = _QUIET, Text(f"quiet for {duration(seconds)}   ", _QUIET[1])
    text = Text(at_work(item))
    doing = quiet.append_text(_doing(item))
    if item.problems:
        text = pad(cut(text, grid.workers), grid.workers).append("   ").append(in_short(item.problems), "yellow")
    elif not below:
        text.append("   ").append_text(doing)
    id = Text(clean(item.id), "bold")
    id.truncate(grid.ids, overflow="ellipsis")
    return _row(grid, item, now, text, [_indented(grid, doing)] if below else [], mark=mark, id=id)


def at_work(item: ItemState) -> str:
    """Who works at a running item, in which step, and in which attempt."""
    # The name of the pipeline is around all of them, so it says nothing.
    innermost = [step for step in item.steps if not any(other.startswith(f"{step}/") for other in item.steps)]
    step = ", ".join(clean(step.removeprefix(f"{item.steps[0]}/")) for step in innermost if step != item.steps[0])
    return _place(step, item.agent or ("checks" if item.checking else ""), item.attempt, item.attempts)


def cut_off_at(item: ItemState) -> str:
    """Where an item was when its run stopped."""
    assert item.cut_off
    step = item.cut_off.step.partition("/")[2]
    place = _place(clean(step), item.cut_off.agent, item.cut_off.attempt, item.cut_off.attempts)
    return f"stopped at {place}" if place else "stopped"


def _place(step: str, agent: str, attempt: int, attempts: int) -> str:
    place = f"{clean(agent)} in {step}" if agent and step else clean(agent) or step
    return ", ".join(part for part in (place, f"attempt {attempt}/{attempts}" if attempt else "") if part)


def _doing(item: ItemState) -> Text:
    """What happens in a running item just now."""
    written = next((line for line in map(clean, reversed(item.text.splitlines())) if line), "")
    if item.retrying or item.trials:
        return Text(retry_or_trials(item), _RETRY[1] if item.retrying else "dim")
    if item.checking:
        return Text("the checks are running", "dim")
    # What an agent does to get into its folder is not what it does there.
    return Text(re.sub(r"^(→ \S+: )(?:(?:cd \S+|set -\w+(?: pipefail)?)(?: ?(?:&&|;))? )+", r"\1", written), "dim")


def retry_or_trials(item: ItemState) -> str:
    """Both, when the trials themselves are a retry."""
    trials = f"{item.trials_ended} of {item.trials} trials ended" if item.trials else ""
    retry = f"retry {item.retry}: {clean(item.retrying)}" if item.retrying else ""
    return "  ".join(part for part in (trials, retry) if part)


def _quiet_s(item: ItemState, now: float) -> float:
    """How long nothing has happened in a running item, or 0 if that is not long yet."""
    seconds = now - (item.last_at or now)
    return seconds if seconds >= _QUIET_S and not item.trials else 0


def _ended_live(grid: _Grid, item: ItemState, now: float) -> list[Text]:
    """One row, with as much of the reason as fits."""
    reason, problems = clean(reason_of(item)), those_that_stop(item.problems)
    if problems and reason != clean(item.reason or ""):
        reason = ": ".join(filter(None, finding(problems[0]))) if len(problems) == 1 else in_short(problems)
    id = Text(clean(item.id), "bold")
    id.truncate(grid.ids, overflow="ellipsis")
    return _row(grid, item, now, reason, id=id)


def _ended_alike(grid: _Grid, group: Sequence[ItemState], now: float) -> list[Text]:
    """One row for all items that ended with the same words, and their IDs, whole."""
    row = _with_reason(grid, group[0], now, id=_how_many(group), figures=False)
    ids = flow([Text(clean(item.id), "bold") for item in group], min(grid.page, READABLE) - 4)
    return [*row, *(Text("    ").append_text(line) for line in ids)]


def _how_many(group: Sequence[ItemState]) -> Text:
    return Text(many(len(group), "item"), "bold")


def _with_reason(
    grid: _Grid, item: ItemState, now: float, id: Text | None = None, *, figures: bool = True
) -> list[Text]:
    """The reason, and below it what was found."""
    indent = grid.page - grid.room if grid.room >= ROOM else 4
    first, *more = first_lines(clean(reason_of(item)), min(grid.page - indent, READABLE), 3)
    below = [Text(" " * indent + line) for line in more]
    problems = those_that_stop(item.problems)
    found = [finding(problem) for problem in problems[:_PROBLEMS]]
    names = max((Text(name).cell_len for name, _ in found), default=0)
    for name, what in found:
        start = Text.assemble("    ", pad(Text(name, "yellow"), names), "   " if names else "")
        if grid.page - start.cell_len < ROOM:
            start, what = Text("    "), f"{name}: {what}" if name else what
        for line in first_lines(what, min(grid.page - start.cell_len, READABLE), grid.lines):
            below.append(start.append(line))
            start = Text(" " * (start.cell_len - Text(line).cell_len))
    if len(problems) > _PROBLEMS:
        below.append(_indented(grid, Text(f"and {many(len(problems) - _PROBLEMS, 'more problem')}", "dim")))
    return _row(grid, item, now, first, below, id=id, figures=figures)


def _too_many(rows: list[int], room: int) -> int:
    """How many items, of so many rows each, to leave out so that the others and a line about them fit."""
    return 0 if sum(rows) <= room else sum(so_far > room - 1 for so_far in accumulate(rows))


# The totals


def goes_on(before: RunState, plan: Plan, only: Collection[str]) -> list[Text]:
    """What a run does in a record that has one already: which items it runs, which it leaves as they are, and how to
    run those again that someone may expect it to run."""
    kept = [item.status for id, item in before.items.items() if id not in plan.items and (id in only or not only)]
    counts = [f"{kept.count(status)} {status}" for status in MARKS if status in kept]
    says = f"This run goes on with {many(len(plan.items), 'item')}." if plan.items else "There is nothing left to run."
    if counts:
        says += f" {' and '.join(counts)} {'stays as it is' if len(kept) == 1 else 'stay as they are'}."
    if not plan.changed:
        hint = f"To run it again all the same, add --redo {before.pipeline}." if only and not plan.items else ""
        return [Text(says), *([typed(hint)] if hint else [])]
    if len(plan.changed) == 1:
        which, again = f"The folder of {plan.changed[0]} has", "it"
    else:
        which, again = f"The folders of {', '.join(map(clean, plan.changed))} have", "them"
    named = shlex.join(option for id in plan.changed for option in only_option(id))
    hint = f"{which} changed since then. To run {again} again, add --redo {before.pipeline} {named}"
    return [Text(says), typed(hint)]


def _totals(state: RunState, now: float, width: int) -> list[Text]:
    title = [Text(clean(state.pipeline), "bold"), Text(many(len(state.items), "item"))]
    title += [Text(duration(state.seconds(now))), Text(cost(state)), Text(f"{tokens(state.tokens)} tokens", "dim")]
    if state.some_cost_unknown:
        title.append(Text("a part of the cost was not reported", "dim"))
    if last := state.last_run(now):
        seconds, usd, unknown = last
        spent = cost(Spent(cost_usd=usd, some_cost_unknown=unknown))
        title.append(Text(f"{'last' if state.ended_at else 'this'} run {duration(seconds)} {spent}", "dim"))
    counts = [
        Text(f"{mark} {count} {status}", style)
        for status, (mark, style) in MARKS.items()
        if (count := state.count(status)) or status == "done"  # That none is done yet is worth a word.
    ]
    running = [item for item in state.items.values() if item.status == "running"]
    retrying = sum(item.retrying is not None for item in running)
    quiet = sum(not item.retrying and _quiet_s(item, now) > 0 for item in running)
    for (mark, style), count, name in ((_RETRY, retrying, "retrying"), (_QUIET, quiet, "quiet")):
        if count:
            counts.append(Text(f"{mark} {count} {name}", style))
    width = max(width - 2, 1)
    bar = [_bar(state, min(width, READABLE))] if width < ENDLESS - 2 else []
    return [*bar, *flow(title, width), *flow(counts, width)]


def _bar(state: RunState, width: int) -> Text:
    """The part of the items that has ended, in the colours of how they did. The rest is thin and grey, because it says
    nothing about how far a running item is."""
    total = max(len(state.items), 1)
    bar = Text()
    so_far = 0
    ended: tuple[Status, ...] = ("done", "rejected", "failed")
    for status in ended:
        so_far += state.count(status)
        bar.append("━" * (round(width * so_far / total) - len(bar)), MARKS[status][1])
    return bar.append("─" * (width - len(bar)), "dim")
