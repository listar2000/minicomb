"""The stages of a pipeline, and how the items of a run move through them. A pipeline is ordinary Python and says
nowhere what its stages are, so they are read from what the items did."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from statistics import median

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
    """How the items stand here. One that has gone on is `done`, whatever became of it. While one is at an earlier stage
    again, it is missing, because it has to come back here."""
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
        """The attempts whose checks found problems, with another attempt to come."""
        return [
            part for parts in self.parts.values() for part in parts if part.problems and part.attempt < part.attempts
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
        self._last_at = 0.0
        for event in events:
            self.apply(event)

    def apply(self, event: Event) -> None:
        if event.kind == "run_started":
            self.apply(Event("run_ended", at=self._last_at))  # The run before it may have died, without an end.
            self._histories |= {id: History(id) for id in event.data["items"] if id not in self._histories}
        if event.item in self._histories:
            self._histories[event.item].apply(event)
        elif not event.item:
            for history in self._histories.values():
                history.apply(event)
        self._last_at = event.at

    def read(self, items: Mapping[str, ItemState]) -> dict[Name, Stage]:
        """The stages to which any of the `items` has come, in the order in which they go through them."""
        ways = self._ways()
        stages: dict[Name, Stage] = {}
        places: dict[Name, list[int]] = {}
        for id, way in ways.items():
            for part in way:
                stage = stages.setdefault(_name(part), Stage(*_name(part)))
                if id not in stage.parts:
                    places.setdefault(_name(part), []).append(sum(id in other.parts for other in stages.values()))
                stage.parts.setdefault(id, []).append(part)
                stage.tokens += part.tokens
                stage.cost_usd += part.cost_usd
                stage.some_cost_unknown |= part.some_cost_unknown
        stages = {name: stages[name] for name in sorted(stages, key=lambda name: median(places[name]))}
        _connect(stages, ways.values())
        for id, way in ways.items():
            _place(stages, items[id], way)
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


def _connect(stages: Mapping[Name, Stage], ways: Iterable[Sequence[Part]]) -> None:
    order = {name: n for n, name in enumerate(stages)}
    for way in ways:
        earlier = {run: {_name(part) for part in way if part.run < run} for run in {part.run for part in way}}
        ahead = set()
        for before, part in _moves(way):
            here, there = _name(before), _name(part)
            if order[here] < order[there]:
                # A run that goes on with an item does not repeat a call that was saved.
                if not any(order[here] < order[saved] < order[there] for saved in earlier[part.run]):
                    ahead.add((here, there))
            elif here != there and before.run == part.run:  # The next run starts at the top.
                stages[here].back[there] += 1
        for here, there in ahead:
            stages[here].then[there] += 1
    for stage in stages.values():
        for there in stage.then:
            stages[there].column = max(stages[there].column, stage.column + 1)


def _moves(way: Sequence[Part]) -> Iterator[tuple[Part, Part]]:
    """Each part after the one that ended just before it began, or after several, because parts can run at once."""
    going_on: list[Part] = []
    ended: list[Part] = []
    for part in way:
        ended += [other for other in going_on if other.ended_at and other.ended_at <= part.started_at]
        going_on = [other for other in going_on if not other.ended_at or other.ended_at > part.started_at]
        last = max((other.started_at for other in ended), default=0)  # What ended before that is over for good.
        ended = [other for other in ended if other.started_at == last or (other.ended_at or 0) > last]
        yield from ((before, part) for before in ended)
        going_on.append(part)


def _place(stages: Mapping[Name, Stage], item: ItemState, way: Sequence[Part]) -> None:
    """Say in each stage to which the item came how it stands there."""
    now_at = {_name(part) for part in way if part.ended_at is None}
    if not now_at and item.status != "running":
        now_at = {_name(part) for part in way[-1:]}
    furthest = max((stages[name].column for name in now_at), default=len(stages))
    for name in {_name(part) for part in way}:
        if name in now_at:
            stages[name].items[item.id] = item.status
        elif item.ended_at or stages[name].column <= furthest:
            stages[name].items[item.id] = "done"


def _seconds(parts: Sequence[Part], now: float) -> float:
    """How long any of them ran, because some can run at once."""
    total = until = 0.0
    for part in parts:
        ended = part.ended_at or now
        total += max(ended - max(until, part.started_at), 0)
        until = max(until, ended)
    return total
