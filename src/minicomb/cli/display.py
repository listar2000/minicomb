"""Draws the run state in the terminal. docs/cli.md describes what it looks like."""

from __future__ import annotations

import io
import math
import re
import sys
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from itertools import accumulate
from threading import Lock

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.live import Live
from rich.text import Text

from minicomb.engine.events import Event, ItemState, RunState, Status, fold

MARKS: dict[Status, tuple[str, str]] = {
    "done": ("✓", "green"),
    "rejected": ("✗", "yellow"),
    "failed": ("!", "red"),
    "running": ("▸", "cyan"),
    "waiting": ("·", "dim"),
}
"""The mark and the colour of each status. Its name is always there too, so nobody has to see the colour."""
_RETRY = ("↻", "magenta")
_QUIET = ("◷", "yellow")
_QUIET_S = 120
"""A running item is quiet when nothing has happened in it for this long. Most tools and requests take less. Trials take
much longer, so an item that waits for the trials of a `solve` is never quiet."""
_SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
WIDEST = 100
"""In a wider terminal, the figures at the right would be too far from the names at the left."""
_NARROW = 68
"""In a narrower terminal, an item's row leaves out its cost, and its text gets two rows."""


def render(state: RunState, *, now: float) -> RenderableType:
    """Draw the state of a run. It reads nothing else, so `run`, `watch` and `show` all look the same."""
    return _Drawing(state, now)


def display(earlier: Iterable[Event] = ()) -> AbstractContextManager[Callable[[Event], None]]:
    """Follow a run: `with display() as show`, and then `show(event)` for each event, from one thread.

    In a terminal it keeps drawing the state. Elsewhere it prints a line for each change. Either way it leaves a
    summary when the block ends, unless nothing was shown. What happened `earlier` in the same record counts in the
    state, but no line is printed for it.
    """
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")  # Not every encoding has our marks, or what an agent writes.
    console = Console()
    # With FORCE_COLOR, as many CI systems set it, rich takes any output for a terminal.
    in_terminal = sys.stdout.isatty() and console.is_interactive
    return _draw(console, earlier) if in_terminal else _print_changes(console, earlier)


@contextmanager
def _draw(console: Console, earlier: Iterable[Event] = ()) -> Iterator[Callable[[Event], None]]:
    state = fold(earlier)
    lock = Lock()  # `Live` draws from a thread of its own, so the clock goes on while a pipeline is busy.
    following = True
    last_width = console.width

    def drawing() -> Group:
        nonlocal last_width
        width, height = console.size
        if width < last_width:
            console.clear()  # The terminal has wrapped the lines on it, so `Live` would not find them all.
        last_width = width
        with lock:
            lines = _lines(console, state, time.time(), width, height - 1 if following else None)
        return Group(Text(), *lines)

    # `Live` shows what is printed above the drawing. When standard error goes to a file, it has to get there.
    in_terminal = sys.stderr.isatty()
    live = Live(get_renderable=drawing, console=console, refresh_per_second=10, redirect_stderr=in_terminal)

    def show(event: Event) -> None:
        with lock:
            state.apply(event)
        live.start()

    try:
        yield show
    finally:
        following = False
        live.stop()


@contextmanager
def _print_changes(console: Console, earlier: Iterable[Event]) -> Iterator[Callable[[Event], None]]:
    state = fold(earlier)
    started = False
    printed: dict[str, tuple[object, ...]] = {}

    def show(event: Event) -> None:
        nonlocal started
        started = True
        state.apply(event)
        item = state.items.get(event.item or "")
        if item is None:
            return
        if event.kind == "step_ended" and not item.steps:
            return  # That was the pipeline itself, so the item ends too, and its line says more.
        change = (item.status, _step(item), item.attempt, item.retries)
        if printed.get(item.id) != change or (event.kind == "trials_ended" and item.trials):
            printed[item.id] = change
            print(_plain_line(state, item, event.at), flush=True)

    try:
        yield show
    finally:
        if started:
            console.print(Text(), render(state, now=time.time()), sep="\n")


def _plain_line(state: RunState, item: ItemState, now: float) -> str:
    parts = [f"{duration(state.seconds(now)):>7}", clean(item.id), item.status, _step(item)]
    if item.attempts:
        parts.append(f"attempt {item.attempt}/{item.attempts}")
    if item.retrying or item.trials:
        parts.append(_retry_or_trials(item))
    if item.reason:
        parts.append(clean(item.reason))
    return "  ".join(part for part in parts if part)


@dataclass(frozen=True)
class _Drawing:
    state: RunState
    now: float

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        yield from _lines(console, self.state, self.now, options.max_width)


@dataclass(frozen=True)
class _Layout:
    console: Console
    width: int
    names: int
    """The width of the column of item IDs."""
    steps: int
    """The width of the column of steps, and of the status of an item that ended."""
    stacked: bool
    """Whether the ID of an item that ended stands above its status and reason, and not beside them."""

    @property
    def narrow(self) -> bool:
        return self.width < _NARROW


def _lines(console: Console, state: RunState, now: float, width: int, height: int | None = None) -> list[Text]:
    """The whole display. With a `height`, it leaves out what does not fit."""
    # Two columns stay free. A terminal may draw a character wider than expected, and it shows ^C behind the last line.
    width = max(min(width - 2, WIDEST), 1)
    running = [item for item in state.items.values() if item.status == "running"]
    ended = [item for item in state.items.values() if item.status in ("rejected", "failed")]
    ended.sort(key=lambda item: item.ended_at or 0)
    names = max((cell_len(clean(item.id)) for item in running + ended), default=0)
    steps = max((cell_len(_step(item)) for item in running), default=0)
    layout = _Layout(
        console,
        width,
        names=min(names, width // 3),
        steps=max(min(steps, width // 4), len("rejected")),
        stacked=width < _NARROW or (height is None and names > width // 3),
    )

    head = _head(layout, state, now)
    text_rows = 2 if layout.narrow else 1
    ended_rows = 2 if layout.stacked else 1
    more_running = more_ended = 0
    troubled = {item.id for item in running if item.retrying or _quiet_s(item, now)}
    if height is not None:
        room = height - len(head) - 2  # An empty line comes before each of the two lists.
        more_ended = _too_many([ended_rows] * len(ended), max(room - len(running) * (1 + text_rows), room // 3))
        room -= (len(ended) - more_ended) * ended_rows + bool(more_ended)
        while text_rows and len(running) * (1 + text_rows) > room:
            text_rows -= 1
        if len(running) + len(troubled) > room:  # Not all of them fit, so these come first, the longest quiet on top.
            running.sort(key=lambda item: item.last_at or now if item.id in troubled else math.inf)
        more_running = _too_many([1 + (text_rows or item.id in troubled) for item in running], room)

    lines = head
    if running:
        lines.append(Text())
        for item in running[: len(running) - more_running]:
            lines += _running(layout, item, now, text_rows or int(item.id in troubled))
        if more_running:
            lines.append(Text(f"… {more_running} more running", "dim"))
    if ended:
        lines.append(Text())
        if more_ended:
            lines.append(Text(f"… {more_ended} more rejected or failed", "dim"))
        for item in ended[more_ended:]:
            lines += _ended(layout, item, whole=height is None)
    if state.ended_at is not None and state.count("waiting"):
        left = many(state.count("waiting"), "item")
        lines += [Text(), Text(f"{left} left. Run the same command again to go on.", "dim")]
    for line in lines:
        line.truncate(width, overflow="ellipsis")
    return lines


def _too_many(rows: list[int], room: int) -> int:
    """How many items, of so many rows each, to leave out so that the others and a line about them fit."""
    return 0 if sum(rows) <= room else sum(so_far > room - 1 for so_far in accumulate(rows))


def _quiet_s(item: ItemState, now: float) -> float:
    """How long nothing has happened in a running item, or 0 if that is not long yet."""
    seconds = now - (item.last_at or now)
    return seconds if seconds >= _QUIET_S and not item.trials else 0


def _head(layout: _Layout, state: RunState, now: float) -> list[Text]:
    title = Text.assemble((clean(state.pipeline), "bold"), (f"   {many(len(state.items), 'item')}", "dim"))
    figures = Text(f"{tokens(state.tokens)} tokens{_figures(state.seconds(now), state)}")
    one_line = title.cell_len + 3 + figures.cell_len <= layout.width

    counts = []
    for status, (mark, style) in MARKS.items():
        count = state.count(status)
        text = f"{count} {status}" if layout.narrow else f"{mark} {count} {status}"
        counts.append(Text(text, style if count else "dim"))
    counts = flow(counts, layout.width)
    running = [item for item in state.items.values() if item.status == "running"]
    retrying = sum(item.retrying is not None for item in running)
    quiet = sum(not item.retrying and _quiet_s(item, now) > 0 for item in running)
    look = ((_RETRY, retrying, "retrying"), (_QUIET, quiet, "quiet"))
    more = Text("   ").join(Text(f"{mark} {count} {status}", style) for (mark, style), count, status in look if count)
    if more and counts[-1].cell_len + 2 + more.cell_len <= layout.width:
        counts[-1] = _spread(counts[-1], more, layout.width)
    elif more:
        counts.append(more)

    titles = [_spread(title, figures, layout.width)] if one_line else [title, figures]
    return [*titles, _bar(state, layout.width), *counts]


def _bar(state: RunState, width: int) -> Text:
    total = len(state.items)
    ended = sum(state.count(status) for status in ("done", "rejected", "failed"))
    label = f"  {ended} / {total}"
    width = max(width - len(label), 0)
    bar = Text()
    so_far = 0
    for status, (_, style) in MARKS.items():
        so_far += state.count(status)
        end = round(width * so_far / max(total, 1))
        bar.append(("─" if status in ("running", "waiting") else "━") * (end - len(bar)), style)
    return bar.append(label)


def _running(layout: _Layout, item: ItemState, now: float, text_rows: int) -> list[Text]:
    """A row of facts, and `text_rows` rows of what the item is doing. If that is 0, it goes into the row."""
    mark = _SPINNER[int(now * 10) % len(_SPINNER)], MARKS["running"][1]
    quiet = Text()
    if item.retrying:
        mark = _RETRY
    elif seconds := _quiet_s(item, now):
        mark, quiet = _QUIET, Text(f"quiet for {duration(seconds)}  ", _QUIET[1])
    left = _start(layout, mark, item, _step(item))
    seconds = now - (item.started_at or now)
    if layout.narrow:
        attempt = f"{item.attempt}/{item.attempts}" if item.attempts else ""
        right = Text(f"{attempt}{duration(seconds):>8}")
    else:
        attempt = f"attempt {item.attempt}/{item.attempts}" if item.attempts else ""
        right = Text(f"{attempt}{_figures(seconds, item)}")
    if text_rows:
        first, *others = _doing(layout, item, layout.width - 2 - quiet.cell_len, text_rows)
        below = [Text.assemble("  ", quiet, first), *(Text("  ").append(row) for row in others)]
        return [_spread(left, right, layout.width), *below]
    room = layout.width - left.cell_len - right.cell_len - 6
    if room >= 10:
        left.append("   ").append(_doing(layout, item, room, 1)[0])
    return [_spread(left, right, layout.width)]


def _doing(layout: _Layout, item: ItemState, width: int, rows: int) -> list[Text]:
    """What a running item is doing, always in `rows` rows, so that the items below it stay where they are."""
    text, style, streams = "…", "dim", False
    written = next((line for line in map(clean, reversed(item.text.splitlines())) if line), None)
    if item.retrying or item.trials:
        text, style = _retry_or_trials(item), _RETRY[1] if item.retrying else style
    elif written:
        text, streams = written, not written.startswith("→ ")
    elif item.problems:
        text = f"checks found: {clean(item.problems[0])}"
    lines = _wrap(layout, text, width - 1)
    if streams and len(lines) > rows:
        lines = lines[-rows:]  # The end, because that is where the agent is writing.
        lines[0] = f"…{lines[0]}"
    return [Text(line, style) for line in [*_first(lines, rows), *[""] * (rows - len(lines))]]


def _ended(layout: _Layout, item: ItemState, *, whole: bool) -> list[Text]:
    """An item that was rejected or failed, and why. When `whole`, its ID is never cut, since `--only` needs all of it,
    and the reason gets four rows. Otherwise each gets one."""
    mark = MARKS[item.status]
    above = []
    if layout.stacked:
        name = clean(item.id)
        names = _wrap(layout, name, layout.width - 2) if whole else [name]
        above = [Text.assemble(mark, " ", (names[0], "bold")), *(Text(f"  {row}", "bold") for row in names[1:])]
        start = Text.assemble("  ", (f"{item.status:<8}", mark[1]), "   ")
    else:
        start = _start(layout, mark, item, item.status, mark[1]).append("   ")
    indent = " " * start.cell_len
    wrapped = _wrap(layout, clean(item.reason or ""), layout.width - start.cell_len - 1)
    reason = _first(wrapped, 4 if whole else 1)
    return [*above, start.append(reason[0]), *(Text(indent + row) for row in reason[1:])]


def _first(lines: list[str], count: int) -> list[str]:
    return lines if len(lines) <= count else [*lines[: count - 1], f"{lines[count - 1]}…"]


def _start(layout: _Layout, mark: tuple[str, str], item: ItemState, step: str, style: str = "") -> Text:
    """The first three columns of an item's row."""
    name, second = Text(clean(item.id), "bold"), Text(step, style)
    name.truncate(layout.names, overflow="ellipsis", pad=True)
    second.truncate(layout.steps, overflow="ellipsis", pad=True)
    return Text.assemble(mark, " ", name, "   ", second)


def _step(item: ItemState) -> str:
    """The innermost steps that are running, without the name of the pipeline, which is around all of them."""
    innermost = [step for step in item.steps if not any(other.startswith(f"{step}/") for other in item.steps)]
    return ", ".join(clean(step.removeprefix(f"{item.steps[0]}/")) for step in innermost)


def _retry_or_trials(item: ItemState) -> str:
    """Both, when the trials themselves are a retry."""
    trials = f"{item.trials_ended} of {item.trials} trials ended" if item.trials else ""
    retry = f"retry {item.retry}: {clean(item.retrying)}" if item.retrying else ""
    return "  ".join(part for part in (trials, retry) if part)


def _spread(left: Text, right: Text, width: int) -> Text:
    """`left` and `right` at the two ends of a line. `left` is cut when there is too little room."""
    left.truncate(max(width - right.cell_len - 2, 0), overflow="ellipsis", pad=True)
    return Text.assemble(left, "  ", right)


def flow(parts: list[Text], width: int) -> list[Text]:
    """Put parts on one line, and on the next when they do not fit."""
    lines = [parts[0]]
    for part in parts[1:]:
        if lines[-1].cell_len + 3 + part.cell_len <= width:
            lines[-1] = Text.assemble(lines[-1], "   ", part)
        else:
            lines.append(part)
    return lines


def _wrap(layout: _Layout, text: str, width: int) -> list[str]:
    """`text` in lines of at most `width`. There is always one, even if it is empty."""
    return [line.plain.rstrip() for line in Text(text).wrap(layout.console, max(width, 1))]


def clean(text: str) -> str:
    """`text` as one line that cannot change the terminal, for whatever an agent or a tool may have written.

    It leaves out control characters, and invisible ones that turn the text around or join characters into one. So
    each character is as wide as rich expects.
    """
    text = " ".join(re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text).split())
    return "".join(c for c in text if unicodedata.category(c)[0] != "C" and c not in "\ufe0e\ufe0f")


def duration(seconds: float) -> str:
    minutes, seconds = divmod(max(int(seconds), 0), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def tokens(count: int) -> str:
    for size, unit in ((1_000_000, "M"), (1_000, "k")):
        if count >= size:
            return f"{count / size:.1f}{unit}"
    return str(count)


def cost(usd: float, *, some_unknown: bool) -> str:
    """What something cost, with a plus when it may be more because the cost of a part was not reported.

    It is short even when no cost is known, so that the columns stay where they are during a run.
    """
    if some_unknown and not usd:
        return "$ ?"
    return f"${usd:,.2f}{'+' if some_unknown else ''}"


def _figures(seconds: float, spent: RunState | ItemState) -> str:
    """Time and cost as two columns. Those of the items stand below those of the run."""
    return f"{duration(seconds):>10}  {cost(spent.cost_usd, some_unknown=spent.some_cost_unknown):>8}"


def many(count: int, thing: str) -> str:
    return f"{count} {thing}{'' if count == 1 else 's'}"
