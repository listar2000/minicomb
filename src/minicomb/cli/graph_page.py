"""The page of a run as a graph: a card for each stage of its pipeline, which says how the items stand there, and arrows
for how they moved. docs/cli.md describes what it looks like."""

from __future__ import annotations

import sys
from collections import Counter
from collections.abc import Hashable, Mapping, Set
from typing import Any

from rich.console import Console, Group
from rich.style import Style
from rich.styled import Styled
from rich.text import Text

from minicomb.cli.run_page import ENDED, bar, counts, totals
from minicomb.cli.text import ENDLESS, READABLE, clean, cost, cut, duration, flow, pad
from minicomb.engine.events import RunState, Status
from minicomb.engine.stages import Name, Stage

_WIDTHS = 22, 30
"""How wide a card is at least and at most, with its border."""
_LOWEST = 6
"""How high it is at least."""
_BESIDE = 3
"""The room for arrows between two columns."""
_SENT_BACK = "yellow"


def graph_page(
    state: RunState, stages: Mapping[Name, Stage], now: float, width: int, height: int | None = None
) -> list[Text]:
    """The graph above the totals of the run. With a `height`, the cards say less if they have to."""
    below = totals(state, now, width)
    if not stages:
        return below
    room = ENDLESS if height is None else max(height - len(below) - 1, 0)
    graph = _graph(state, stages, now, READABLE if width == ENDLESS else width - 2, room)
    if len(graph) > room:
        graph = [*graph[: max(room - 1, 0)], cut("  … the rest needs a higher terminal", width, "dim")]
    return [*graph, Text(), *below][-(height or 0) :]


def _graph(state: RunState, stages: Mapping[Name, Stage], now: float, width: int, room: int) -> list[Text]:
    """The columns of stages from left to right. Those that do not fit go on below from right to left, and so on."""
    hook = sys.excepthook
    from netext import ArrowTip, ConsoleGraph, EdgeRoutingMode, EdgeSegmentDrawingMode, Magnet  # It is slow to import.
    from netext.layout_engines import StaticLayout

    sys.excepthook = hook  # netext puts one of its own there.

    count = 1 + max(stage.column for stage in stages.values())
    columns = [[name for name, stage in stages.items() if stage.column == n] for n in range(count)]
    abreast = max(min((width + _BESIDE) // (_WIDTHS[0] + _BESIDE), count), 1)
    rows = [columns[n : n + abreast] for n in range(0, count, abreast)]
    wide = min((width + _BESIDE) // abreast - _BESIDE, _WIDTHS[1])
    # The room for arrows below a card. What goes back may also pass below the last row.
    below, last = (3, 3) if any(stage.back for stage in stages.values()) else (2, 0)
    above_each_other = sum(max(map(len, row)) for row in rows)
    highest = (room + below - last) // above_each_other - below
    cards = _cards(state, stages, now, wide - 4, max(highest, _LOWEST) - 2)
    high = len(next(iter(cards.values()))) + 2

    nodes: dict[Hashable, dict[str, Any]] = {}
    top = 0
    for n, row in enumerate(rows):
        whole = max(map(len, row)) * (high + below)
        for place, column in enumerate(row):
            for m, name in enumerate(column):
                nodes[name] = {
                    "$x": (abreast - 1 - place if n % 2 else place) * (wide + _BESIDE) + wide // 2,
                    "$y": top + (whole - len(column) * (high + below)) // 2 + m * (high + below) + high // 2,
                    "$content-renderer": lambda *_, card=cards[name]: Styled(Group(*card), "default not dim"),
                    # Of the border. Without a style of its own, what is in it would have this one too.
                    "$style": Style.parse("cyan" if "running" in stages[name].items.values() else "dim"),
                }
        top += whole

    edges = []
    for name, stage in stages.items():
        for there in [*stage.then, *stage.back]:
            around = there in stage.back and nodes[there]["$y"] == nodes[name]["$y"]  # Below the cards between them.
            look = {
                "$style": Style.parse(_SENT_BACK if there in stage.back else "dim"),
                "$start-magnet": Magnet.BOTTOM if around else Magnet.AUTO,
                "$end-arrow-tip": ArrowTip.ARROW,
                "$edge-routing-mode": EdgeRoutingMode.ORTHOGONAL,
                "$edge-segment-drawing-mode": EdgeSegmentDrawingMode.BOX_ROUNDED,
            }
            edges.append((name, there, look))
    console = Console(width=width, height=1, force_terminal=True)  # Without both, rich takes 80x25 for `TERM=dumb`.
    graph = ConsoleGraph(nodes=nodes, edges=edges, layout_engine=StaticLayout(), console=console)
    lines = []
    for parts in console.render_lines(graph, pad=False):
        lines.append(Text.assemble(*((part.text, part.style or "") for part in parts)))
        lines[-1].rstrip()
    return lines


def _cards(state: RunState, stages: Mapping[Name, Stage], now: float, width: int, most: int) -> dict[Name, list[Text]]:
    """What there is to say about each stage. All have as many lines, so that the arrows between them are straight."""
    at = Counter(id for stage in stages.values() for id, status in stage.items.items() if status == "running")
    alone = {id for id, count in at.items() if count == 1}
    cards = {name: _card(state, stages, name, alone, now, width) for name in stages}
    longest = max(map(len, cards.values()))
    lines = [n for n in range(longest) if n != 1 or any(card[1] for card in cards.values())]
    if len(lines) > most:
        lines.remove(2)  # The bar says the same as the numbers below it.
    filled = {name: [*card, *[Text()] * longest] for name, card in cards.items()}
    return {name: [pad(cut(card[n], width), width) for n in lines[:most]] for name, card in filled.items()}


def _card(
    state: RunState, stages: Mapping[Name, Stage], name: Name, alone: Set[str], now: float, width: int
) -> list[Text]:
    """What matters most comes first, because the end may be cut. Whether an item retries or is quiet is known only for
    all that it does, so a card says it of those that are at this stage `alone`."""
    stage = stages[name]
    title, step = _named(state, stage)
    stand = Counter(stage.items.values())
    running = [state.items[id] for id, status in stage.items.items() if status == "running" and id in alone]
    in_order: dict[Status, int] = {status: stand[status] for status in (*ENDED, "running")}
    lines = [Text(title, "bold"), Text(f"in {step}" if step else "", "dim"), bar(in_order, len(state.items), width)]
    lines += flow(counts(stand, running, now), width)

    figures = [Text(f"{'median ' if len(stage.parts) > 1 else ''}{duration(stage.median_s(now))}")]
    if stage.tokens or stage.cost_usd or stage.some_cost_unknown:
        figures.append(Text(cost(stage)))
    lines += flow(figures, width)
    for (there, agent), times in stage.back.items():
        to = agent or there.rpartition("/")[2] or _named(state, stages[there, agent])[0]
        lines.append(Text(f"↺ {times} back to {clean(to)}", _SENT_BACK))
    if stage.sent_back:
        lines.append(Text(f"↺ {len(stage.sent_back)}/{stage.attempts} sent back", _SENT_BACK))
        lines.append(Text(", ".join(f"{clean(check)} {times}" for check, times in stage.found.most_common()), "dim"))
    return lines


def _named(state: RunState, stage: Stage) -> tuple[str, str]:
    """What a stage is called, and the step around it, if there is one."""
    if stage.agent or any(part.number for parts in stage.parts.values() for part in parts):
        return clean(stage.agent) or "checks", clean(stage.step)
    around, _, name = stage.step.rpartition("/")
    return clean(name or state.pipeline), clean(around)
