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

from minicomb.engine.events import Event, ItemState, Spent, Status
from minicomb.engine.parts import Part, Parts

type Name = tuple[str, str]
"""A step, without the pipeline's own around it, and who works there: an agent, or `checks` on their own. Either can be
empty."""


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
    is missing, for example when it was sent back, so while it is at a stage that leads here. So is one whose work here
    was cancelled."""
    then: Counter[Name] = field(default_factory=Counter)
    """How many items went on to each stage behind this one."""
    back: Counter[Name] = field(default_factory=Counter)
    """How many times an item was sent back to each stage before this one, in the run in which that was most often."""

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
            if part.attempt and part.problems and (part.run, part.step, part.call, part.attempt + 1) in loops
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
        self._histories: dict[str, Parts] = {}
        for event in events:
            self.apply(event)

    def apply(self, event: Event) -> None:
        if event.kind == "run_started":
            self._histories |= {id: Parts(id) for id in event.data["items"] if id not in self._histories}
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
                stage.add(part)
            _connect(stages, self._histories[id], way)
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
        is still to come then, and the step itself is no stage. Neither is one whose own code broke in an earlier run of
        the item."""
        ways = {
            id: [part for part in parts if part.number or part.outcome == "done" or part.run == parts[-1].run]
            for id, history in self._histories.items()
            for parts in [history.parts]
        }
        within = {f"{_name(part)[0]}{'/' if part.number else ''}" for way in ways.values() for part in way}
        for id, history in self._histories.items():
            for part in history.begun:
                if not any(step.startswith(f"{_name(part)[0]}/") for step in within):
                    ways[id].append(part)
        return {id: sorted(way, key=lambda part: part.started_at) for id, way in ways.items()}


def _name(part: Part) -> Name:
    # A step that an item runs again has a number behind its name. A loop can begin with its checks, without its agent.
    agent = part.agent or (part.call or "").rpartition(".work")[0] or ("checks" if part.call else "")
    return re.sub(r"#\d+", "", part.step.partition("/")[2]), agent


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


def _connect(stages: Mapping[Name, Stage], history: Parts, way: Sequence[Part]) -> None:
    """Add how an item went from stage to stage. A run that goes on with it repeats the way up to there, so of all its
    runs the highest number counts."""
    order = {name: n for n, name in enumerate(stages)}
    moves: Counter[tuple[Name, Name]] = Counter()
    for run in {part.run for part in way}:
        _, _, in_run = _follow([part for part in (*way, *history.found) if part.run == run], history.steps)
        moves |= in_run
    for (here, there), times in moves.items():
        if order[here] < order[there]:
            stages[here].then[there] += 1
        elif here != there:
            stages[here].back[there] += times


class _Call(NamedTuple):
    """A call of a step, or a part outside of those."""

    started_at: float
    ended_at: float
    first: frozenset[Name]
    last: frozenset[Name]
    """The stages with which it began and ended. There are several if they ran at once."""


def _follow(
    parts: Iterable[Part], steps: Mapping[tuple[int, str], tuple[float, float]], depth: int = 2
) -> tuple[frozenset[Name], frozenset[Name], Counter[tuple[Name, Name]]]:
    """The stages with which a call of a step began and ended, and the moves from stage to stage within it. What ended
    just before something else began led to it. Calls that run at once have no part in each other."""
    inside: dict[tuple[int, str], list[Part]] = {}
    calls: list[_Call] = []
    moves: Counter[tuple[Name, Name]] = Counter()
    for part in parts:
        names = part.step.split("/")
        if len(names) >= depth:
            inside.setdefault((part.run, "/".join(names[:depth])), []).append(part)
        else:
            alone = frozenset({_name(part)})
            calls.append(_Call(part.started_at, _end(part), alone, alone))
    for call, its_parts in inside.items():
        first, last, within = _follow(its_parts, steps, depth + 1)
        calls.append(_Call(*steps[call], first, last))
        moves += within
    calls.sort(key=lambda call: call.started_at)
    began: set[Name] = set()
    led: set[tuple[tuple[_Call, ...], Name, Name]] = set()  # Several that led to several others at once are one move.
    for n, call in enumerate(calls):
        before = _just_before(call.started_at, calls[:n])
        began |= set() if before else call.first
        led |= {(before, here, there) for other in before for here in other.last for there in call.first}
    moves.update((here, there) for _, here, there in led)
    return frozenset(began), frozenset(name for call in _just_before(inf, calls) for name in call.last), moves


def _just_before(at: float, calls: Sequence[_Call]) -> tuple[_Call, ...]:
    """Those that had ended by then, with no other in between."""
    ended = [call for call in calls if call.ended_at <= at]
    latest = max((call.started_at for call in ended), default=0)
    return tuple(call for call in ended if call.ended_at > latest or call.started_at == latest)


def _end(part: Part) -> float:
    return part.ended_at or inf


def _place(
    stages: Mapping[Name, Stage], behind: Mapping[Name, set[Name]], item: ItemState, way: Sequence[Part]
) -> None:
    """Say in each stage to which the item came how it stands there."""
    last = [part for part in way if _end(part) >= way[-1].started_at]  # Nothing began after these.
    broke = sorted((part for part in last if part.status in ("rejected", "failed")), key=_end)
    here = broke[:1] or last[-1:]  # The first one that broke stopped the others.
    if item.status == "waiting":
        here = [part for part in last if part.status == "stopped"] or here
    elif item.status in ("running", "done"):
        here = [part for part in last if part.status == "running"]
    at = {_name(part) for part in here}
    # A step whose own code was cancelled is `failed`.
    off = ("stopped",) if item.status == "done" else ("stopped", "failed")
    cancelled = {_name(part) for part in last if part.status in off}
    for name in {_name(part) for part in way}:
        if name in at:
            stages[name].items[item.id] = item.status
        elif name not in cancelled and (item.ended_at or not any(name in behind[other] for other in at)):
            stages[name].items[item.id] = "done"


def _seconds(parts: Sequence[Part], now: float) -> float:
    """How long any of them ran, because some can run at once."""
    total = until = 0.0
    for part in parts:
        ended = part.ended_at or now
        total += max(ended - max(until, part.started_at), 0)
        until = max(until, ended)
    return total
