"""The stages of a pipeline, and how the items of a run move through them. A pipeline is ordinary Python and says
nowhere what its stages are, so they are read from what the items did."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import combinations
from math import inf
from statistics import median
from typing import NamedTuple

from minicomb.engine.events import Event, ItemState, Status
from minicomb.engine.history import History, Part, Spent

type Name = tuple[str, str]
"""A step, without the pipeline's own around it, and who works there. Either can be empty."""


@dataclass
class Stage(Spent):
    """An agent, LLM or solver at work in a step, with the checks of its loop. Checks outside a loop are one too, and so
    is a step in which nothing of this happens."""

    step: str
    agent: str
    column: int = 0
    """How many stages an item went through before this one, at most."""
    parts: dict[str, list[Part]] = field(default_factory=dict)
    """What each item did here."""
    items: dict[str, Status] = field(default_factory=dict)
    """How the items stand here. One that has gone on is `done`, whatever became of it. One that still has to come here
    is missing, for example when it was sent back, so while it is at a stage that leads here."""
    then: Counter[Name] = field(default_factory=Counter)
    """How many items went on to each stage behind this one."""
    back: Counter[Name] = field(default_factory=Counter)
    """How many times an item was sent back to each stage before this one."""

    @property
    def attempts(self) -> int:
        """How many attempts its loops made in all."""
        return sum(part.attempt > 0 for parts in self.parts.values() for part in parts)

    @property
    def sent_back(self) -> list[Part]:
        """The attempts whose checks found problems, and after which their loop went on."""
        return [
            part
            for parts in self.parts.values()
            for loops in [{(part.run, part.step, part.call, part.attempt) for part in parts}]
            for part in parts
            if part.problems and (part.run, part.step, part.call, part.attempt + 1) in loops
        ]

    @property
    def found(self) -> Counter[str]:
        """How many of these each check sent back. Checks at the same time can both do it."""
        return Counter(result["name"] for part in self.sent_back for result in part.results if result["problems"])

    def median_s(self, now: float) -> float:
        """How long an item is here, over all its visits. One that is still here counts only if all are."""
        left = [parts for parts in self.parts.values() if all(part.ended_at for part in parts)]
        return median(_seconds(parts, now) for parts in left or self.parts.values())


class Stages:
    """What each item of a run did, for reading the stages from it at any time."""

    def __init__(self, events: Iterable[Event] = ()) -> None:
        self._histories: dict[str, History] = {}
        for event in events:
            self.apply(event)

    def apply(self, event: Event) -> None:
        if event.kind == "run_started":
            self._histories |= {id: History(id) for id in event.data["items"] if id not in self._histories}
        for id in [event.item] if event.item else self._histories:
            if id in self._histories:
                self._histories[id].apply(event)

    def read(self, items: Mapping[str, ItemState]) -> dict[Name, Stage]:
        """The stages to which any of the `items` has come, each after those from which they come to it."""
        ways = self._ways()
        stages = {name: Stage(*name) for name in _in_order(ways.values())}
        for id, way in ways.items():
            for part in way:
                stage = stages[_name(part)]
                stage.parts.setdefault(id, []).append(part)
                stage.tokens += part.tokens
                stage.cost_usd += part.cost_usd
                stage.some_cost_unknown |= part.some_cost_unknown
            _connect(stages, way)
        behind: dict[Name, set[Name]] = {}
        for name, stage in reversed(stages.items()):
            behind[name] = {*stage.then, *(further for there in stage.then for further in behind[there])}
        for stage in stages.values():
            for there in stage.then:
                stages[there].column = max(stages[there].column, stage.column + 1)
        for id, way in ways.items():
            _place(stages, behind, items[id], way)
        return stages

    def _ways(self) -> dict[str, list[Part]]:
        """The parts of each item, and a step that has just begun, unless an item before this one did more in it. That
        is still to come then, and the step itself is no stage."""
        ways = {id: history.parts for id, history in self._histories.items()}
        within = {f"{_name(part)[0]}{'/' if part.number else ''}" for way in ways.values() for part in way}
        for id, history in self._histories.items():
            for part in history.begun:
                if not any(step.startswith(f"{_name(part)[0]}/") for step in within):
                    ways[id].append(part)
        return {id: sorted(way, key=lambda part: part.started_at) for id, way in ways.items()}


def _name(part: Part) -> Name:
    # A step that an item runs again has a number behind its name.
    return re.sub(r"#\d+", "", part.step.partition("/")[2]), part.agent


def _in_order(ways: Iterable[Sequence[Part]]) -> list[Name]:
    """Each stage after those to which most items came before it."""
    firsts = [list(dict.fromkeys(_name(part) for part in way)) for way in ways]
    times = Counter(pair for names in firsts for pair in combinations(names, 2))
    left = dict.fromkeys(name for names in firsts for name in names)
    before = {name: {other for other in left if times[other, name] > times[name, other]} for name in left}
    order = []
    while left:
        order.append(min(left, key=lambda name: len(before[name] & left.keys())))
        del left[order[-1]]
    return order


def _connect(stages: Mapping[Name, Stage], way: Sequence[Part]) -> None:
    """Add how an item went from stage to stage."""
    order = {name: n for n, name in enumerate(stages)}
    ahead: set[tuple[Name, Name]] = set()
    saved: set[Name] = set()
    for run in sorted({part.run for part in way}):
        parts = [part for part in way if part.run == run]
        moves: Counter[tuple[Name, Name]] = Counter()
        _follow(parts, moves)
        for there in {_name(part) for part in parts}:
            before = {here for here, to in moves if to == there and order[here] < order[there]}
            # A run that goes on with an item does not repeat what was saved, so that is where it comes from.
            nearest = max((order[here] for here in before), default=-1)
            if skipped := {name for name in saved if nearest < order[name] < order[there]}:
                ends = {name for name in skipped if not any((name, other) in ahead for other in skipped)}
                before = set() if there in saved else ends
            ahead |= {(here, there) for here in before}
        for (here, there), times in moves.items():
            if order[here] > order[there]:
                stages[here].back[there] += times
        saved |= {_name(part) for part in parts}
    for here, there in ahead:
        stages[here].then[there] += 1


class _Call(NamedTuple):
    """A call of a step, or a part outside of those."""

    started_at: float
    ended_at: float
    last: frozenset[Name]
    """The stages with which it ended. There are several if they ran at once."""


def _follow(
    way: Sequence[Part], moves: Counter[tuple[Name, Name]], depth: int = 1
) -> tuple[frozenset[Name], frozenset[Name]]:
    """Count the moves from stage to stage within a call of a step, and return the stages with which it began and ended.
    What ended just before something else began led to it. Calls that run at once have no part in each other."""
    calls: dict[str | int, list[Part]] = {}
    for part in way:
        names = part.step.split("/")
        calls.setdefault(names[depth] if len(names) > depth else part.number, []).append(part)
    began: set[Name] = set()
    seen: list[_Call] = []
    led: set[tuple[tuple[_Call, ...], Name, Name]] = set()  # Several that led to several others at once are one move.
    for call, parts in calls.items():
        alone = frozenset({_name(parts[0])})
        first, last = _follow(parts, moves, depth + 1) if isinstance(call, str) else (alone, alone)
        before = _just_before(parts[0].started_at, seen)
        began |= set() if before else first
        led |= {(before, here, there) for other in before for here in other.last for there in first}
        seen.append(_Call(parts[0].started_at, max(map(_end, parts)), last))
    moves.update((here, there) for _, here, there in led)
    return frozenset(began), frozenset(name for other in _just_before(inf, seen) for name in other.last)


def _just_before(at: float, seen: list[_Call]) -> tuple[_Call, ...]:
    """Those that had ended by then, with no other in between. What ended before them is taken out of `seen`."""
    ended = [call for call in seen if call.ended_at <= at]
    latest = max((call.started_at for call in ended), default=0)
    before = tuple(call for call in ended if call.ended_at > latest or call.started_at == latest)
    seen[:] = [*before, *(call for call in seen if call.ended_at > at)]
    return before


def _end(part: Part) -> float:
    return part.ended_at or inf


def _place(
    stages: Mapping[Name, Stage], behind: Mapping[Name, set[Name]], item: ItemState, way: Sequence[Part]
) -> None:
    """Say in each stage to which the item came how it stands there."""
    at = {_name(part) for part in _at(item, way)}
    for name in {_name(part) for part in way}:
        if name in at:
            stages[name].items[item.id] = item.status
        elif item.ended_at or not any(name in behind[here] for here in at):
            stages[name].items[item.id] = "done"


def _at(item: ItemState, way: Sequence[Part]) -> list[Part]:
    """What the item does now, or did when it ended or was cut off."""
    if item.status == "running" or not way:
        return [part for part in way if part.ended_at is None]
    last = [part for part in way if _end(part) >= way[-1].started_at]
    if item.status == "waiting" and (stopped := [part for part in last if part.outcome == "stopped"]):
        return stopped
    broke = [part for part in last if part.status in ("rejected", "failed")]
    return [min(broke, key=_end) if broke else max(last, key=_end)]  # The first one that broke stopped the others.


def _seconds(parts: Sequence[Part], now: float) -> float:
    """How long any of them ran, because some can run at once."""
    total = until = 0.0
    for part in parts:
        ended = part.ended_at or now
        total += max(ended - max(until, part.started_at), 0)
        until = max(until, ended)
    return total
