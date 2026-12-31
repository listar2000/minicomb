"""Follows a run, or one item of it, while it goes on: a page that keeps up with it in a terminal, and lines of plain
text elsewhere. It draws the run state and reads nothing else, so `show --follow` shows what `run` shows."""

from __future__ import annotations

import io
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager, suppress

from rich.console import Console, Group
from rich.live import Live
from rich.text import Text

from minicomb.cli.graph_page import graph_page
from minicomb.cli.item_page import live_item_page, version_line
from minicomb.cli.run_page import (
    at_work,
    doing,
    goes_on,
    live_page,
    no_more,
    quiet_for,
    quiet_s,
    retry_or_told,
    starts_a_sandbox,
)
from minicomb.cli.text import ENDLESS, clean, cost, cut, duration, in_short, pad, reason_of
from minicomb.engine.record.events import Event, ItemState, RunState, fold
from minicomb.engine.record.parts import Parts
from minicomb.engine.record.stages import Stages


def display(
    earlier: Sequence[Event] = (),
    *,
    name: Callable[[], str] = str,
    item: str | None = None,
    graph: bool = False,
) -> AbstractContextManager[Callable[[Event], None]]:
    """Follow a run, or one `item` of it: `with display() as show`, and then `show(event)` for each event, from one
    thread.

    In a terminal it keeps drawing the page of the run or the item, and takes it away when the block ends. The page of
    the run begins with its `name`, which is asked for only after the first event.
    Elsewhere it prints that name, and then a line for each change and when an item goes quiet. With an `item`, it
    prints no name, but also a line for each tool that an agent uses and each new version of its files. What happened
    `earlier` in the same record counts in the state, but no line is printed for it, except to say what is running
    already.
    """
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")  # Not every encoding has our marks, or what an agent writes.
    console = Console()
    # With FORCE_COLOR, as many CI systems set it, rich takes any output for a terminal.
    in_terminal = sys.stdout.isatty() and console.is_interactive
    return (
        _draw(console, earlier, name=name, item=item, graph=graph)
        if in_terminal
        else _print_changes(earlier, item, name)
    )


@contextmanager
def _draw(
    console: Console,
    earlier: Sequence[Event] = (),
    *,
    name: Callable[[], str] = str,
    item: str | None = None,
    graph: bool = False,
) -> Iterator[Callable[[Event], None]]:
    state = fold(earlier)
    history = Parts(item, earlier) if item else None
    stages = Stages(earlier) if graph else None
    lock = threading.Lock()  # `Live` draws from a thread of its own, so the clock goes on while a pipeline is busy.
    last_width = console.width

    def drawing() -> Group:
        nonlocal last_width
        width, height = console.size
        if width < last_width:
            console.clear()  # The terminal has wrapped the lines on it, so `Live` would not find them all.
        last_width = width
        with lock:
            now = time.time()
            room = height - 2  # Above it is an empty line, and below it the cursor.
            # `Live` draws before the first event too, when a new run has no name yet. Or another command took the item.
            if not state.items or (history and history.id not in state.items):
                lines = []
            elif history:
                lines = live_item_page(state.items[history.id], history.parts, now, width, room)
            elif stages:
                lines = graph_page(state, stages.read(state.items), name(), now, width, room)
            else:
                lines = live_page(state, name(), now, width, room)
        return Group(Text(), *(cut(line, width) for line in lines))

    # `Live` shows what is printed above the drawing. When standard error goes to a file, it has to get there.
    in_terminal = sys.stderr.isatty()
    live = Live(
        get_renderable=drawing, console=console, refresh_per_second=10, redirect_stderr=in_terminal, transient=True
    )

    def show(event: Event) -> None:
        with lock:
            state.apply(event)
            lines = goes_on(state) if earlier and event.kind == "items_chosen" else []
            for reader in filter(None, (history, stages)):
                reader.apply(event)
        if lines:  # Without the lock, because `Live` has its own while it waits for this one.
            console.print(*lines, sep="\n", soft_wrap=True)
        live.start()

    try:
        yield show
    finally:
        live.stop()


_ENDS = (
    "item_queued",
    "step_started",
    "call_reused",
    "checks_ended",
    "committed",
    "call_saved",
    "call_stopped",
    "step_ended",
)
"""Events after which no line says at once where the item is, because what comes next does. A step may only find again
what is saved."""

_LOOK_S = 10
"""How long to wait before looking again whether nothing came next, an item has gone quiet, or a sandbox takes long to
start."""

_SLOW_S = 10
"""A sandbox that takes this long to start gets a line. Most take a few seconds."""


@contextmanager
def _print_changes(
    earlier: Sequence[Event], only: str | None = None, name: Callable[[], str] = str
) -> Iterator[Callable[[Event], None]]:
    state = fold(earlier)
    history = Parts(only, earlier) if only else None
    printed: dict[str, tuple[object, ...]] = {}
    told: dict[tuple[str, float | None], float] = {}
    """How long nothing had happened in an item when a line said so, by its ID and when something last did."""
    named = bool(only)
    lock = threading.Lock()
    over = threading.Event()

    def write(item: ItemState, now: float, what: str) -> None:
        id = pad(clean(item.id), min(max(Text(clean(id)).cell_len for id in state.items), 40))
        parts = [f"{duration(state.seconds(now)):>7}", id.plain, f"{item.status:<8}", what]
        print("  ".join(parts).rstrip(), flush=True)

    def tell(item: ItemState, now: float, *, is_news: bool = True) -> None:
        change = item.status, tuple(item.steps), item.attempt, item.retries, item.told
        if printed.get(item.id) != change:
            what = _what(state, item, now)
            if (what and is_news) or item.id not in printed:
                write(item, now, what)
            printed[item.id] = change

    def look() -> None:
        """Say which items are quiet, and say it again when that has become twice as long. Of a sandbox that takes long
        to start, say it once."""
        now = time.time()
        for item in state.items.values():
            if item.status == "running" and only in (None, item.id) and not item.retrying:
                tell(item, now)
                before, seconds = told.get((item.id, item.last_at), 0), quiet_s(item, now)
                if not before and starts_a_sandbox(item) and now - (item.last_at or now) >= _SLOW_S:
                    seconds = seconds or _SLOW_S
                if seconds and seconds >= 2 * before:
                    told[item.id, item.last_at] = seconds
                    parts = at_work(item), quiet_for(item, now).plain, doing(item).plain
                    write(item, now, "  ".join(filter(None, parts)))

    def keep_looking() -> None:
        while not over.wait(_LOOK_S):
            with lock, suppress(OSError):  # When nobody reads the output any more, the next event finds that out.
                look()

    def show(event: Event) -> None:
        with lock:
            tell_all_about(event)

    def tell_all_about(event: Event) -> None:
        nonlocal named
        if not named:  # At once, because nothing else tells it if this command is killed.
            print(f"run {name()}", flush=True)
            named = True
        if not printed:
            for item in state.items.values():
                if item.status == "running" and only in (None, item.id):
                    tell(item, event.at)
        state.apply(event)
        if earlier and event.kind == "items_chosen":
            print(*(line.plain for line in goes_on(state)), sep="\n", flush=True)
        if event.kind == "no_more_items":
            print(f"{duration(state.seconds(event.at)):>7}  {no_more(state)}", flush=True)
        item = state.items.get(event.item or "")
        if history:
            seen = len(history.versions)
            history.apply(event)
            for version in history.versions[seen:]:
                write(state.items[history.id], event.at, f"new version {version_line(version)}")
        if item and only in (None, item.id) and event.kind not in _ENDS:
            tell(item, event.at)
            if event.kind == "machine_lost":
                why = cut(clean(event.data["error"]), ENDLESS).plain
                write(item, event.at, f"it lost its machine, so it goes on from what was saved, on another one: {why}")
            if event.kind == "save_failed":
                write(item, event.at, f"its machine is not saved: {cut(clean(event.data['error']), ENDLESS).plain}")
            if event.kind == "calls_gone":
                lost = f"finished calls and replies: {event.data['count']}"
                write(item, event.at, f"makes again what the last save of its machine does not have ({lost})")
            if only and event.kind == "tool":
                write(item, event.at, cut(f"{clean(item.whose(event))} → {clean(event.data['text'])}", ENDLESS).plain)

    looking = threading.Thread(target=keep_looking, daemon=True)
    looking.start()
    try:
        yield show
    finally:
        over.set()
        looking.join()


def _what(state: RunState, item: ItemState, now: float) -> str:
    """What the line of a change says after the status."""
    if item.status == "running":
        parts = [at_work(item), retry_or_told(item)]
    else:
        ended = sum(each.ended_at is not None for each in state.items.values())
        parts = [duration(item.seconds(now)), cost(item), f"{ended}/{len(state.items)} ended"]
        parts.append(clean(reason_of(item)))
    if found := in_short(item):
        parts.append(f"problems: {found}")
    return "  ".join(filter(None, parts))
