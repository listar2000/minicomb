"""The page of a run: a row for each item, and the totals below them. It is made from the run state, so `run`, `watch`
and `show` all show the same. docs/cli.md describes what it looks like."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import accumulate
from typing import Any

from rich.console import Console, ConsoleOptions, RenderableType, RenderResult
from rich.text import Text

from minicomb.cli.text import (
    ENDLESS,
    MARKS,
    READABLE,
    as_argument,
    briefly,
    clean,
    cost,
    cut,
    duration,
    finding,
    first_lines,
    flow,
    in_short,
    last_said,
    many,
    needed_in_all,
    pad,
    reason_of,
    those_that_stop,
    tokens,
    typed,
)
from minicomb.engine.events import ItemState, RunState, Status, total

_RETRY = ("↻", "magenta")
_QUIET = ("◷", "yellow")
_QUIET_S = 300
"""A running item is quiet when nothing has happened in it for this long. A healthy one hardly ever is: a request, or a
tool such as a test suite, may take four minutes. Trials take much longer, so an item that waits for the trials of a
`solve` is never quiet."""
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
ENDED: tuple[Status, ...] = ("done", "rejected", "failed")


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
    """The page while the run goes on. With a `height`, items that are done have a row too while there is room for all,
    and a running item gets as many lines as fit. If one for each is still too much, a line says how many are left
    out."""
    items = sorted(state.items.values(), key=lambda item: item.ended_at or 0)
    running = [item for item in state.items.values() if item.status == "running"]
    ended = _alike([item for item in items if item.status in ("rejected", "failed")])
    done = [item for item in items if item.status == "done"] if height is not None else []
    below = totals(state, now, width)

    if height is None or len(running) + len(ended) < height:
        grids = [_grid([*running, *done], ended, now, width, running=lines) for lines in (3, 2)]
        for before in (done, []):
            for grid in grids:
                page = [[line for item in before for line in _row(grid, item, now)]]
                page += [[line for item in running for line in _running(grid, item, now)]]
                page += [_spaced([_ended(grid, group, now) for group in ended])]
                lines = _with_names(grid, page, below)
                if height is None or len(lines) <= height:
                    return lines

    assert height is not None  # Without one, all of it fits.
    grid = _grid([*running, *done], ended, now, width, running=1)
    rows = 2 if grid.room < ROOM else 1
    room = height - len(below) - 3  # The names of the columns, and an empty line after each list.
    heights = [rows + (len(group) > 1) for group in reversed(ended)]
    more_ended = too_many(heights, max(room - len(running) * rows, room // 3))
    room -= sum(heights[: len(ended) - more_ended]) + bool(more_ended)
    if more_running := too_many([rows] * len(running), room):  # These come first then, the longest quiet on top.
        running.sort(key=lambda item: item.last_at or now if item.retrying or quiet_s(item, now) else math.inf)
    going_on = [
        [line for item in running[: len(running) - more_running] for line in _running(grid, item, now)],
        [line for group in ended[more_ended:] for line in _ended_live(grid, group, now)],
    ]
    if more_running:
        going_on[0].append(Text(f"  … {more_running} more running", "dim"))
    if more_ended:
        going_on[1].insert(0, Text(f"  … {sum(map(len, ended[:more_ended]))} more rejected or failed", "dim"))
    return _with_names(grid, going_on, below)[-height:]  # In a very small terminal, the totals matter most.


def _with_names(grid: _Grid, lists: Iterable[list[Text]], totals: Sequence[Text]) -> list[Text]:
    """A page of lists of rows, with an empty line after each of them."""
    lines = [line for each in lists if each for line in [*each, Text()]]
    return [*([_names(grid)] if lines else []), *lines, *totals]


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
    waiting = [item for item in items if item.status == "waiting" and not item.cut_off]
    bad = [item for status in ("rejected", "failed") for item in items if item.status == status]

    ended, not_begun = _alike(bad), _alike(waiting)
    grid = _grid([*done, *cut_off, *running], [*not_begun, *ended], now, width, lines=lines)

    blocks = [_row(grid, item, now, "" if (value := returned[item.id]) is None else briefly(value)) for item in done]
    blocks += [_row(grid, item, now, text := cut_off_at(item), needs=len(text)) for item in cut_off]
    blocks += [_running(grid, item, now, moves=False) for item in running]
    blocks += [_row(grid, group[0], now, "", _ids(group, grid, whole=True), group=group) for group in not_begun]
    blocks += [_ended(grid, group, now) for group in ended]

    return _with_names(grid, [_spaced(blocks)], totals(state, now, width))


def _spaced(blocks: Sequence[list[Text]]) -> list[Text]:
    """The rows of items, in which one of several lines stands apart."""
    lines: list[Text] = []
    before: list[Text] = []
    for block in blocks:
        if before and max(len(before), len(block)) > 1:
            lines.append(Text())
        lines += block
        before = block
    return lines


def _alike(items: Iterable[ItemState]) -> list[list[ItemState]]:
    """Items that ended, or did not begin yet. Those of which the same words can be said are one group, if there are
    enough of them. It stands where the last of them would."""
    same: dict[object, list[ItemState]] = {}
    for item in items:
        words = item.status, item.reason, item.problems
        same[words] = [*same.pop(words, []), item]
    return [
        part for group in same.values() for part in ([group] if len(group) >= _SAME else [[item] for item in group])
    ]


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
    running: int = 3
    """How many lines a running item gets, at most. With one, every item gets as few as possible."""

    @property
    def room(self) -> int:
        """What is left for a row's text."""
        return self.page - (2 + self.ids + 3 + _STATUS + 3 + self.times + 3 + self.costs + 3)


def _grid(
    items: Sequence[ItemState],
    ended: Sequence[Sequence[ItemState]],
    now: float,
    width: int,
    *,
    lines: int = 1,
    running: int = 3,
) -> _Grid:
    def widest(texts: Iterable[str], least: str) -> int:
        return max(Text(text).cell_len for text in (*texts, least))

    groups = [*([item] for item in items), *ended]
    width = max(width - 2, 1)  # A terminal may draw a character wider than expected, and it shows ^C at the end.
    times = widest((duration(item.seconds(now)) for group in groups for item in group), "time")
    costs = widest((cost(total(group)) for group in groups), "$0.00+")
    ids = widest((_id(group).plain for group in groups), "item")
    without = _Grid(width, 0, times, costs)
    ids = max(min(ids, without.room + 3), len("item"))
    room = without.room - ids
    workers = widest((at_work(item) for item in items if item.status == "running"), "")
    if room < ROOM or (running == 1 and room < workers * 5 // 3):
        workers = min(workers, room * 3 // 5 if room >= ROOM else width // 2)
    return _Grid(width, ids, times, costs, workers, lines, running)


def _id(group: Sequence[ItemState]) -> Text:
    return Text(clean(group[0].id) if len(group) == 1 else many(len(group), "item"), "bold")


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
    group: Sequence[ItemState] = (),
    needs: int = 0,
) -> list[Text]:
    """The row of an item, or of a `group` of them. Its `text` stands below it when there is too little room beside it,
    or less than it `needs`, and an ID that is wider than its column stands above the rest."""
    style = MARKS[item.status][1]
    id = id or _id(group or [item])
    start = Text.assemble(mark or MARKS[item.status], " ", id)
    above = [start] if id.cell_len > grid.ids else []
    row = Text.assemble(
        pad(Text() if above else start, 2 + grid.ids),
        "   ",
        pad(Text(item.status, "" if item.status == "running" else style), _STATUS),
        "   ",
        pad("" if len(group) > 1 else duration(item.seconds(now)), grid.times, right=True),
        "   ",
        pad(cost(total(group or [item])), grid.costs, right=True),
    )
    if not text:
        row.rstrip()
        return [*above, row, *below]
    if grid.room < max(ROOM, needs):
        return [*above, row, _indented(grid, text), *below]
    return [*above, Text.assemble(row, "   ", cut(text, grid.room)), *below]


def _indented(grid: _Grid, text: Text | str) -> Text:
    return Text("    ").append_text(cut(text, grid.page - 4))


def _running(grid: _Grid, item: ItemState, now: float, *, moves: bool = True) -> list[Text]:
    """A row that says who works at what. Beside that or below it is what the last checks found, and then what is done
    just now. With fewer lines, more of this shares one, and what may need a look comes first, because the end may be
    cut."""
    mark = MARKS["running"]
    if moves:
        mark = _SPINNER[int(now * 10) % len(_SPINNER)], mark[1]
    if item.retrying:
        mark = _RETRY
    elif quiet_s(item, now):
        mark = _QUIET
    needs_a_look = mark in (_RETRY, _QUIET)
    who = Text(at_work(item))
    found = Text(in_short(item.problems) if item.problems else "", "yellow")
    just_now = _side_by_side(quiet_for(item, now), doing(item))
    beside, below = found, [just_now]
    room = grid.room - grid.workers - 3
    if grid.running == 1:
        beside, below = found or just_now, []
        if needs_a_look:
            who, beside = _side_by_side(just_now, who, found), Text()
    elif found.cell_len > room and grid.running > 2:
        beside, below = Text(), [found, just_now]
    elif found.cell_len > room and room < ROOM:
        beside, below = Text(), [_side_by_side(*((just_now, found) if needs_a_look else (found, just_now)))]
    if beside and (who or found):
        who = pad(cut(who, grid.workers), grid.workers)
    id = _id([item])
    id.truncate(grid.ids, overflow="ellipsis")
    under = [_indented(grid, line) for line in below if line]
    needs = 0 if grid.running == 1 else grid.workers
    return _row(grid, item, now, _side_by_side(who, beside), under, mark=mark, id=id, needs=needs)


def _side_by_side(*texts: Text) -> Text:
    return Text("   ").join(filter(None, texts))


def at_work(item: ItemState) -> str:
    """Who works at a running item, in which step, and in which attempt."""
    # The name of the pipeline is around all of them, so it says nothing.
    innermost = [step for step in item.steps if not any(other.startswith(f"{step}/") for other in item.steps)]
    step = ", ".join(clean(step.removeprefix(f"{item.steps[0]}/")) for step in innermost if step != item.steps[0])
    return _place(step, item.agent or ("checks" if item.checking else ""), item.attempt, item.attempts)


def cut_off_at(item: ItemState) -> str:
    """Where an item was when its run stopped."""
    assert item.cut_off
    was = item.cut_off
    step = clean(was.step.partition("/")[2])
    place = _place(step, was.agent or ("checks" if was.checking else ""), was.attempt, was.attempts)
    return f"stopped at {place}" if place else "stopped"


def _place(step: str, agent: str, attempt: int, attempts: int) -> str:
    place = f"{clean(agent)} in {step}" if agent and step else clean(agent) or step
    return ", ".join(part for part in (place, f"attempt {attempt}/{attempts}" if attempt else "") if part)


def doing(item: ItemState) -> Text:
    """What happens in a running item just now."""
    if item.retrying or item.trials:
        return Text(retry_or_trials(item), _RETRY[1] if item.retrying else "dim")
    if item.checking:
        return Text("the checks are running", "dim")
    nothing = "no output yet" if item.agent else "the pipeline's own code runs"
    return Text(last_said(item.text) or starts_a_sandbox(item) or nothing, "dim")


def starts_a_sandbox(item: ItemState) -> str:
    """What a running item waits for that has nothing to show yet. The first time, the image may have to be built."""
    if item.text or item.checking or not item.attempt or item.kept.machines:
        return ""
    return "a sandbox starts from the last save" if item.kept.save else "a sandbox starts"


def retry_or_trials(item: ItemState) -> str:
    """Both, when the trials themselves are a retry."""
    trials = f"{item.trials_ended} of {item.trials} trials ended" if item.trials else ""
    retry = f"retry {item.retry}: {clean(item.retrying)}" if item.retrying else ""
    return "  ".join(part for part in (trials, retry) if part)


def quiet_s(item: ItemState, now: float) -> float:
    """How long nothing has happened in a running item, or 0 if that is not long yet."""
    seconds = now - (item.last_at or now)
    return seconds if seconds >= _QUIET_S and not item.waits_for_trials else 0


def quiet_for(item: ItemState, now: float) -> Text:
    seconds = quiet_s(item, now)
    return Text(f"quiet for {duration(seconds)}" if seconds and not item.retrying else "", _QUIET[1])


def _ended_live(grid: _Grid, group: Sequence[ItemState], now: float) -> list[Text]:
    """One row, with as much of the reason as fits. A group has a line with as many of its IDs as fit."""
    item = group[0]
    reason, problems = clean(reason_of(item)), those_that_stop(item.problems)
    if problems and reason != clean(item.reason or ""):
        reason = ": ".join(filter(None, finding(problems[0]))) if len(problems) == 1 else in_short(problems)
    id = _id(group)
    id.truncate(grid.ids, overflow="ellipsis")
    return _row(grid, item, now, reason, _ids(group, grid, whole=False), id=id, group=group)


def _ids(group: Sequence[ItemState], grid: _Grid, *, whole: bool) -> list[Text]:
    """The IDs of a group, all of them, or as many as fit on one line and how many more there are."""
    if len(group) == 1:
        return []
    ids = [_id([item]) for item in group]
    width = min(grid.page, READABLE) - 4
    lines = flow(ids, width)
    if len(lines) > 1 and not whole:
        more = f"… {len(ids)} more"
        fit = sum(so_far <= width - len(more) for so_far in accumulate(id.cell_len + 3 for id in ids))
        lines = flow([*ids[:fit], Text(f"… {len(ids) - fit} more", "dim")], width)
    return [Text("    ").append_text(line) for line in lines]


def _ended(grid: _Grid, group: Sequence[ItemState], now: float) -> list[Text]:
    """The reason, below it what was found, and the IDs of a group."""
    item = group[0]
    reason, below = clean(reason_of(item)), []
    if grid.room < max(ROOM, Text(reason).cell_len):
        below = [Text(f"    {line}") for line in first_lines(reason, min(grid.page - 4, READABLE), 3) if line]
        reason = ""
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
    if needed := needed_in_all(item):
        below += [Text(f"    {line}") for line in first_lines(needed, min(grid.page - 4, READABLE), 2)]
    return _row(grid, item, now, reason, [*below, *_ids(group, grid, whole=True)], group=group)


def too_many(rows: list[int], room: int) -> int:
    """How many items, of so many rows each, to leave out so that the others and a line about them fit."""
    return 0 if sum(rows) <= room else sum(so_far > room - 1 for so_far in accumulate(rows))


def to_follow(state: RunState, watch: str, now: float, *, graph: bool = False) -> list[Text]:
    """How to follow one item, which is the one that has been quiet for the longest, if any is, and how to see the run
    as a graph."""
    running = [item for item in state.items.values() if item.status == "running"]
    if not running:
        return []
    item = max(running, key=lambda item: quiet_s(item, now))
    offers = {"To follow one item": f"{watch} {as_argument(item.id)}"}
    if not graph:
        offers["To see it as a graph"] = f"{watch} --graph"
    return [Text.assemble((f"{does}: ", "dim"), typed(command)) for does, command in offers.items()]


# The totals


def goes_on(state: RunState) -> list[Text]:
    """What a run that has just started does in a record that had one before: how many items it runs, which lose
    their results until they are done again, and which stay as they are."""
    count = len(state.plan.items)
    kept = [state.items[id].status for id in asked_for(state) if id not in state.plan.items]
    counts = [f"{kept.count(status)} {status}" for status in MARKS if status in kept]
    says = f"This run goes on with {many(count, 'item')}." if count else "There is nothing left to run."
    if counts:
        says += f" {' and '.join(counts)} {'stays as it is' if len(kept) == 1 else 'stay as they are'}"
        says += " until you name a step to make again, with --redo STEP." if not count and "done" in kept else "."
    lines = [Text(says)]
    if replaced := state.plan.replaced:
        lines.append(Text(f"Done before, and without results until done again: {_some(replaced)}."))
        steps = sorted(set().union(*(state.items[id].kept.not_saved() for id in replaced)))
        lines.append(Text(f"Made again, and then what depends on it: {_some(steps)}."))
    if changed := state.plan.changed:
        which = "The folder of {} has" if len(changed) == 1 else "The folders of {} have"
        lines.append(Text(f"{which.format(_some(changed))} changed since then."))
    return lines


def _some(ids: Sequence[str]) -> str:
    return ", ".join(map(clean, ids[:20])) + (f" and {len(ids) - 20} more" if ids[20:] else "")


def asked_for(state: RunState) -> Sequence[str]:
    """The items that the last run was for. Others in the record may wait, but nobody asked for them."""
    return state.only or tuple(state.items)


def no_more(state: RunState) -> str:
    start = "started" if state.ended_at else "start"
    return f"No more items {start}, because several in a row failed like this: {clean(state.no_more or '')}"


def totals(state: RunState, now: float, width: int) -> list[Text]:
    ended = sum(state.count(status) for status in ENDED)
    items = many(len(state.items), "item")
    title = [Text(clean(state.pipeline), "bold")]
    title += [Text(items if ended == len(state.items) else f"{ended} of {items} ended")]
    spent = state.spent
    title += [Text(duration(state.seconds(now))), Text(cost(spent)), Text(f"{tokens(spent.tokens)} tokens", "dim")]
    if spent.some_cost_estimated:
        title.append(Text("≈ by public prices", "dim"))
    if state.without_price:
        title.append(Text(f"no public price for {', '.join(map(clean, state.without_price))}", "dim"))
    elif spent.some_cost_unknown:
        title.append(Text("a part of the cost was not reported", "dim"))
    if last := state.last_run(now):
        seconds, spent = last
        title.append(Text(f"{'last' if state.ended_at else 'this'} run {duration(seconds)} {cost(spent)}", "dim"))
    by_status = {status: state.count(status) for status in MARKS}
    running = [item for item in state.items.values() if item.status == "running"]
    width = max(width - 2, 1)
    line = [bar({status: by_status[status] for status in ENDED}, len(state.items), min(width, READABLE))]
    lines = [*flow(title, width), *flow(counts(by_status, running, now), width)]
    if state.no_more and not state.ended_at:  # Afterwards, it stands with what to do next.
        lines += [Text(part, "yellow") for part in first_lines(no_more(state), min(width, READABLE), 3)]
    return [*(line if width < ENDLESS - 2 else []), *lines]


def counts(by_status: Mapping[Status, int], running: Sequence[ItemState], now: float) -> list[Text]:
    """How many items there are of each status, and how many of the running ones retry or are quiet."""
    texts = [
        Text(f"{mark} {by_status[status]} {status}", style)
        for status, (mark, style) in MARKS.items()
        if by_status[status]
    ]
    retrying = sum(item.retrying is not None for item in running)
    quiet = sum(not item.retrying and quiet_s(item, now) > 0 for item in running)
    for (mark, style), count, name in ((_RETRY, retrying, "retrying"), (_QUIET, quiet, "quiet")):
        if count:
            texts.append(Text(f"{mark} {count} {name}", style))
    return texts


def bar(by_status: Mapping[Status, int], total: int, width: int) -> Text:
    """How large a part of all items has each status, in its colour. The rest is thin and grey."""
    line = Text()
    so_far = 0
    for status, count in by_status.items():
        so_far += count
        line.append("━" * (round(width * so_far / max(total, 1)) - len(line)), MARKS[status][1])
    return line.append("─" * (width - len(line)), "dim")
