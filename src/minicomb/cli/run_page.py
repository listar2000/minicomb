"""The pages of a run: how it stands while it goes on, and how its items went. They are made from the run state, so
`run` and `show` show the same. docs/run/cli.md describes what they look like."""

from __future__ import annotations

import math
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from statistics import median

from rich.text import Text

from minicomb.cli.text import (
    MARKS,
    READABLE,
    about_plus,
    clean,
    cost,
    costs,
    cut,
    duration,
    flow,
    in_columns,
    last_said,
    many,
    pad,
    stopped_by,
    whole,
)
from minicomb.engine.record.events import ItemState, Place, Plan, RunState, Spent, Status, total

_RETRY = ("↻", "magenta")
_QUIET = ("◷", "yellow")
_QUIET_S = 300
"""A running item is quiet when nothing has happened in it for this long. A healthy one hardly ever is: a request, or a
tool such as a test suite, may take four minutes. Trials take much longer, so an item that waits for the trials of a
`solve` is never quiet."""
_SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
_MANY = 20
"""With more items of one status than this, the page says why they stopped and how often, in place of a row for each."""
_BAR = 60
_INPUT = 30
"""How much of what an item starts from is beside its name."""
ENDED: tuple[Status, ...] = ("done", "rejected", "failed")
IN_ORDER: tuple[Status, ...] = ("rejected", "failed", "running", "paused", "waiting", "done")
"""What needs a look comes first."""


def head(state: RunState, name: str, now: float, width: int) -> list[Text]:
    """What the run is called, and its totals."""
    figures = [Text(f"{state.count('done')} of {len(state.items)} done")]
    figures += [Text(duration(state.seconds(now))), Text(cost(state.spent))]
    if lost := sum(item.machines_lost for item in state.items.values()):
        figures.append(Text(f"{many(lost, 'machine')} lost", "yellow"))
    if unsaved := sum(bool(item.unsaved) for item in state.items.values()):
        figures.append(Text(f"{many(unsaved, 'item')} not saved", "yellow"))
    named = flow([Text(name, "bold"), Text(clean(state.pipeline))], width)
    return [*named, *flow(figures, width), *about_plus(state.spent, state.without_price, width)]


# While it goes on


def live_page(state: RunState, name: str, now: float, width: int, height: int) -> list[Text]:
    """The page while the run goes on, with a line for each item that runs or was stopped. If there are too many, it
    begins with those that may need a look, and says how many are left out."""
    running = [item for item in state.items.values() if item.status == "running"]
    stopped = [item for item in state.items.values() if item.status in ("rejected", "failed")]
    stopped.sort(key=lambda item: item.ended_at or 0, reverse=True)
    by_status = {status: state.count(status) for status in MARKS}
    ended = {status: by_status[status] for status in ENDED}
    above = [*head(state, name, now, width), bar(ended, len(state.items), min(width, _BAR))]
    below = [Text(no_more(state), "yellow")] if state.no_more else []
    below += flow(counts(by_status, running, now), width)

    room = height - len(above) - len(below) - (3 if running else 1) - (2 if stopped else 0)
    for_stopped = min(len(stopped), max(room - len(running), room // 3))
    if len(running) > room - for_stopped:  # The longest quiet on top.
        running.sort(key=lambda item: item.last_at or now if item.retrying or quiet_s(item, now) else math.inf)
    page, for_id = above, max(width // 4, 10)
    if running:
        narrow = max(width // 8, 8)
        # What an item waits for matters more than a long step, and more than its input.
        for for_place, for_input in ((width, width), (narrow, narrow), (narrow, 0)):
            rows = in_columns(
                *(_running(item, now, for_id, for_place, for_input) for item in running[: max(room, 0)]),
                names=["  running", "input", "step", "agent", "attempt", "time", ""],
                right=(4, 5),
                width=width * 10,  # Each stays on its line, which is cut below.
            )
            if max(row.cell_len for row in rows) <= width:
                break
        page += [Text(), rows[0], *_as_many(rows[1:], len(running), room - for_stopped)]
    if stopped:
        rows = in_columns(
            *([_beginning(item, for_id), _input(item, for_id), stopped_by(item)] for item in stopped), width=width * 10
        )
        page += [Text(), Text("Stopped", "dim"), *_as_many(rows, len(stopped), for_stopped)]
    return [cut(line, width) for line in [*page, Text(), *below]][:height]


def _as_many(rows: Sequence[Text], count: int, room: int) -> list[Text]:
    """The rows if there is room for all `count`, or the first ones and how many more there are."""
    if count <= room:
        return [*rows]
    kept = max(room - 1, 0)
    return [*rows[:kept], Text(f"  … {count - kept} more", "dim")]


def _beginning(item: ItemState, width: int, mark: tuple[str, str] | None = None) -> Text:
    return Text.assemble(mark or MARKS[item.status], " ", cut(clean(item.id), width))


def _input(item: ItemState, width: int = _INPUT) -> Text:
    return cut(clean(item.input), min(width, _INPUT)) if item.input and width else Text()


def _running(item: ItemState, now: float, for_id: int, for_place: int, for_input: int) -> list[Text | str]:
    mark = _RETRY if item.retrying else _QUIET if quiet_s(item, now) else (_SPINNER[int(now * 10) % 10], "cyan")
    step, agent = place_of(item)
    attempt = f"{item.attempt}/{item.attempts}" if item.attempt else ""
    note = Text(retry_or_told(item), _RETRY[1] if item.retrying else "dim")
    return [
        _beginning(item, for_id, mark),
        _input(item, for_input),
        cut(step, for_place),
        cut(agent, for_place),
        attempt,
        duration(item.seconds(now)),
        cut(note or quiet_for(item, now), READABLE // 2),
    ]


def counts(by_status: Mapping[Status, int], running: Iterable[ItemState], now: float) -> list[Text]:
    """How many items there are of each status, and how many of the running ones retry or are quiet."""
    told: list[tuple[str, str, int, str]] = [(*MARKS[status], by_status[status], status) for status in MARKS]
    told.append((*_RETRY, sum(item.retrying is not None for item in running), "retrying"))
    told.append((*_QUIET, sum(not item.retrying and quiet_s(item, now) > 0 for item in running), "quiet"))
    return [Text(f"{mark} {count} {name}", style) for mark, style, count, name in told if count]


def bar(by_status: Mapping[Status, int], total: int, width: int) -> Text:
    """How large a part of all items ended with each status, or is at work, in its colour. The rest is thin and grey."""
    line = Text()
    so_far = 0
    for status, count in by_status.items():
        so_far += count
        line.append("━" * (round(width * so_far / max(total, 1)) - len(line)), MARKS[status][1])
    return line.append("─" * (width - len(line)), "dim")


# How it went


def final_page(state: RunState, name: str, now: float, width: int) -> list[Text]:
    """The page of a run that has ended, or how one stands that goes on. The items are grouped by their status."""
    groups = [[item for item in state.items.values() if item.status == status] for status in IN_ORDER]
    few = [item for group in groups if len(group) <= _MANY for item in group]
    cells = dict(zip((item.id for item in few), costs(few), strict=True))
    rows: list[Sequence[Text | str] | Text] = []
    for status, group in zip(IN_ORDER, groups, strict=True):
        if not group:
            continue
        rows += [Text(), Text.assemble((status.capitalize(), MARKS[status][1]), f"  {len(group)}")]
        if len(group) > _MANY:
            rows += _figures(group, now) if status == "done" else _by_reason(group, now, width)
            continue
        for item in group:
            took = duration(item.seconds(now)) if item.started_at or item.ran_before else ""
            why = Text(_why(item, now), no_wrap=True, overflow="ellipsis")
            rows.append([whole(f"  {clean(item.id)}"), _input(item), took, cells[item.id], why])
    return [*head(state, name, now, width), *in_columns(*rows, right=(2, 3), width=width)]


def all_runs_page(runs: Sequence[tuple[str, float | None, RunState | None]], now: float, width: int) -> list[Text]:
    """A line for each run, with its name and when it was started. Without a state, another version wrote it."""
    rows, spent = [], costs(state.spent if state else Spent() for _, _, state in runs)
    for (name, started, state), cell in zip(runs, spent, strict=True):
        when = "unknown" if started is None else time.strftime("%Y-%m-%d %H:%M", time.localtime(started))
        row = [whole(clean(name)), when]
        if state is None:
            rows.append([*row, "", "", "", Text("from another version", "dim")])
            continue
        by_status = {status: state.count(status) for status in MARKS}
        running = [item for item in state.items.values() if item.status == "running"]
        told = Text("   ").join(counts(by_status, running, now))
        rows.append([*row, clean(state.pipeline), duration(state.seconds(now)), cell, told])
    return in_columns(*rows, names=["run", "started", "pipeline", "time", "cost", "items"], right=(3, 4), width=width)


def _why(item: ItemState, now: float) -> str:
    """Why an item is not done yet, in a few words."""
    if item.status == "running":
        return "  ".join(filter(None, (retry_or_told(item), quiet_for(item, now).plain, at_work(item))))
    if item.cut_off:
        return cut_off_at(item)
    return stopped_by(item) if item.status in ("rejected", "failed") else ""


def _by_reason(items: Iterable[ItemState], now: float, width: int) -> list[Text]:
    """How many items have each reason, and which."""
    reasons: dict[str, list[str]] = {}
    for item in items:
        reasons.setdefault(_why(item, now), []).append("  ".join(filter(None, (clean(item.id), _input(item).plain))))
    lines = []
    widest = max(Text(why).cell_len for why in reasons)
    for why, ids in sorted(reasons.items(), key=lambda each: -len(each[1])):
        if why:
            lines.append(Text(f"  {pad(why, widest)}   {len(ids):>3}"))
        longest = max(Text(id).cell_len for id in ids)
        beside = max((min(width, READABLE) - 1) // (longest + 3), 1)
        lines += [
            Text("    " + "   ".join(pad(id, longest).plain for id in ids[n : n + beside]).rstrip(), "dim")
            for n in range(0, len(ids), beside)
        ]
    return lines


def _figures(items: Sequence[ItemState], now: float) -> list[Text]:
    seconds, usd = [item.seconds(now) for item in items], [item.cost_usd for item in items]
    times = [duration(each) for each in (median(seconds), max(seconds))]
    group = total(items)
    spent = [cost(replace(group, cost_usd=each)) for each in (median(usd), max(usd))]
    names = ["", "median", "most"]
    return in_columns(["time", *times], ["cost", *spent], names=names, right=(1, 2), indent=2, width=READABLE)


# A running item


def place_of(item: ItemState | Place) -> tuple[str, str]:
    """The step and the agent at work. The name of the pipeline is around all steps, so it says nothing."""
    running = [item.step] if isinstance(item, Place) else item.steps
    steps = [step for step in running if not any(other.startswith(f"{step}/") for other in running)]
    step = ", ".join(clean(inner) for inner in (step.partition("/")[2] for step in steps) if inner)
    return step, clean(item.agent) or ("checks" if item.checking else "")


def at_work(item: ItemState | Place) -> str:
    """Who works at a running item, in which step, and in which attempt."""
    step, agent = place_of(item)
    place = f"{agent} in {step}" if agent and step else agent or step
    return ", ".join(filter(None, (place, f"attempt {item.attempt}/{item.attempts}" if item.attempt else "")))


def cut_off_at(item: ItemState) -> str:
    """Where an item was when its run stopped."""
    assert item.cut_off
    return " at ".join(filter(None, ("stopped", at_work(item.cut_off))))


def doing(item: ItemState) -> Text:
    """What happens in a running item just now."""
    if item.retrying or item.told:
        return Text(retry_or_told(item), _RETRY[1] if item.retrying else "dim")
    if item.checking:
        return Text("the checks are running", "dim")
    nothing = "no output yet" if item.agent else "the pipeline's own code runs"
    return Text(last_said(item.text) or starts_a_sandbox(item) or nothing, "dim")


def starts_a_sandbox(item: ItemState) -> str:
    """What a running item waits for that has nothing to show yet. The first time, the image may have to be built."""
    if item.text or item.checking or not item.attempt or item.kept.machines:
        return ""
    return "a sandbox starts from the last save" if item.kept.save else "a sandbox starts"


def retry_or_told(item: ItemState) -> str:
    """Both, when what the service does is itself a retry."""
    retry = f"retry {item.retry}: {clean(item.retrying)}" if item.retrying else ""
    return "  ".join(part for part in (clean(item.told), retry) if part)


def quiet_s(item: ItemState, now: float) -> float:
    """How long nothing has happened in a running item, or 0 if that is not long yet."""
    seconds = now - (item.last_at or now)
    return seconds if seconds >= _QUIET_S and not item.waits_outside else 0


def quiet_for(item: ItemState, now: float) -> Text:
    seconds = quiet_s(item, now)
    return Text(f"quiet for {duration(seconds)}" if seconds and not item.retrying else "", _QUIET[1])


# What a command says beside the page


def goes_on(state: RunState) -> list[Text]:
    """What `resume` does: how many items go on, which lose their output until they are done again, which stay as they
    are, and which another command has."""
    plan = state.plan or Plan()
    count = len(plan.items)
    kept = [item.status for id, item in state.items.items() if id not in plan.items]
    stay = [f"{kept.count(status)} {status}" for status in MARKS if status in kept]
    says = f"This run goes on with {many(count, 'item')}." if count else "There is nothing left to run."
    if stay:
        says += f" {' and '.join(stay)} {'stays as it is' if len(kept) == 1 else 'stay as they are'}."
    lines = [Text(says)]
    if replaced := plan.replaced:
        lines.append(Text(f"Done before, and without output until done again: {_some(replaced)}."))
        steps = sorted(set().union(*(state.items[id].kept.not_saved() for id in replaced)))
        lines.append(Text(f"Made again, and then what depends on it or was changed since: {_some(steps)}."))
    return [*lines, *left_alone(state)]


def left_alone(state: RunState) -> list[Text]:
    """What a command says of items that it would have run if another one had not taken them."""
    ids = state.plan.in_use if state.plan else []
    return [Text(f"Left to another command: {_some(ids)}.")] if ids else []


def _some(ids: Sequence[str]) -> str:
    return ", ".join(map(clean, ids[:20])) + (f" and {len(ids) - 20} more" if ids[20:] else "")


def no_more(state: RunState) -> str:
    return f"No more items start, because several in a row failed like this: {clean(state.no_more or '')}"
