"""What an item did, one part after the other, made from the events of its record. The run state only says how things
stand now."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from math import inf
from typing import Any, Literal

from minicomb.engine.events import Event


@dataclass(kw_only=True)
class Spent:
    tokens: int = 0
    cost_usd: float = 0.0
    some_cost_unknown: bool = False

    def add(self, usage: Mapping[str, Any]) -> None:
        self.tokens += usage["input_tokens"] + usage["output_tokens"]
        self.cost_usd += usage["cost_usd"] or 0
        self.some_cost_unknown |= usage["cost_usd"] is None


@dataclass
class Did:
    """Something that an agent wrote, a tool that it used, or an error that was retried."""

    kind: Literal["text", "tool", "retry"]
    text: str
    at: float
    """When it began."""


@dataclass
class Turn(Spent):
    """One turn of an agent or an LLM, or all trials of a `solve`."""

    agent: str
    """For a `solve`, its solver."""
    started_at: float
    model: str = ""
    ended_at: float | None = None
    did: list[Did] = field(default_factory=list)
    error: str | None = None
    """Why it has no whole reply."""
    trials: Mapping[str, int] | None = None
    """How many trials it has and how many `ended`, or once all have, how many `passed` and how many are `valid`."""
    folders: list[str] = field(default_factory=list)
    """Where in the record its trials are."""


@dataclass
class Part(Spent):
    """An attempt of a loop with its checks. Outside a loop, it is a turn, a `verify`, or a `solve`. A step in which
    nothing of this happened is one too, but has no number."""

    number: int
    """Counted through the whole item, from 1."""
    run: int
    """Which run of the item it belongs to, from 1. It has more than one when it was resumed."""
    step: str
    started_at: float
    ended_at: float | None = None
    call: str | None = None
    """What `Event.call` says."""
    agent: str = ""
    """The agent, LLM or solver at work, or nothing for checks alone."""
    attempt: int = 0
    attempts: int = 0
    """Both are 0 outside a loop."""
    turns: list[Turn] = field(default_factory=list)
    """Those of the agent and of the judges that its checks asked."""
    passed: bool | None = None
    """What the checks said, or None if there were none, or none yet."""
    problems: tuple[str, ...] = ()
    results: tuple[Mapping[str, Any], ...] = ()
    """What each check found, as `Report.as_json` gives it."""
    outcome: Literal["", "done", "rejected", "failed", "stopped"] = ""
    """What ended it, if it did not come to its own end. For a step that is a part, how the step ended."""
    error: str | None = None
    """What was raised, if `outcome` comes from that."""
    saved: str = ""
    """The folder in `calls/` where its call was saved last, if that is still there."""

    @property
    def status(self) -> Literal["running", "done", "rejected", "failed", "stopped"]:
        """An attempt whose checks found problems is `rejected`, also when there was another one after it."""
        if self.ended_at is None:
            return "running"
        return self.outcome or ("rejected" if self.passed is False else "done")

    @property
    def is_turn(self) -> bool:
        """Whether it is a turn or a `solve`, outside a loop and outside checks."""
        return bool(self.agent) and not self.attempt


type _Key = tuple[str, str | int | None]
"""A step, and a call or a turn in it. The events of v0.1.0 say neither, so there each step does one thing at a time."""


class History:
    """The parts of an item, over all its runs."""

    def __init__(self, id: str, events: Iterable[Event] = ()) -> None:
        self.id = id
        self.steps: dict[tuple[int, str], tuple[float, float]] = {}
        """When each step began and ended, by the run of the item and the step's name. One without an end has `inf`."""
        self.found: list[Part] = []
        """For each saved call that a run found again, what it did when it was made. A loop, a `verify` or a `solve` has
        the time at which it was found, and so does a step in `steps`."""
        self._parts: list[Part] = []
        self._run = 0
        self._ended = True
        self._steps: dict[str, float] = {}
        """When each step that runs now started, if nothing else happened in it yet."""
        self._reusing: set[str] = set()
        """The steps in which a saved call was found again."""
        self._open: dict[_Key, Part] = {}
        """The part to which what happens now in a call belongs, or in a turn outside any call."""
        self._last: dict[_Key, Part] = {}
        """The part that each call began last. It is saved after that has ended."""
        self._turns: dict[_Key, Turn] = {}
        """The turns that go on."""
        self._last_at = 0.0
        for event in events:
            self.apply(event)

    @property
    def parts(self) -> list[Part]:
        """In the order they started."""
        return sorted(self._parts, key=lambda part: part.started_at)

    @property
    def begun(self) -> list[Part]:
        """The steps that run now and in which nothing else happened yet, without the pipeline's own around them."""
        return [Part(0, self._run, step, at) for step, at in self._steps.items() if "/" in step]

    def apply(self, event: Event) -> None:
        if event.item == self.id:
            self._read(event)
        elif event.kind == "run_ended":
            self._stop(event.at)
        elif event.kind == "run_started":
            self._stop(self._last_at)  # The run before it may have died, and then it has no end.
        self._last_at = event.at

    def _read(self, event: Event) -> None:
        step, data = event.step or "", event.data
        here = step, event.call or event.turn
        part, turn = self._open.get(here), self._turns.get((step, event.turn))
        match event.kind:
            case "item_started":
                self._run += 1
                self._ended = False
            case "item_ended":
                for part in self._parts:  # Two turns in one step share a key in v0.1.0, so one may still be open.
                    if part.ended_at is None:
                        _end(part, event.at)
                self._ended = True
            case "step_started":
                self._steps.pop(step.rpartition("/")[0], None)
                self._steps[step] = event.at
                self.steps[self._run, step] = event.at, inf
            case "step_ended":
                self.steps[self._run, step] = self.steps[self._run, step][0], event.at
                self._end_step(step, event.at, data["outcome"])
            case "call_reused":
                self._reusing.add(step)
                made = [part for part in self._parts if (part.step, part.call) == (step, event.call)]
                for part in (part for part in made if part.run == made[-1].run):
                    times = (event.at, event.at) if event.call else (part.started_at, part.ended_at)
                    self.found.append(Part(0, self._run, step, *times, event.call, part.agent))
            case "attempt_started":
                self._begin(event, data["agent"], data["attempt"], data["attempts"])
            case "turn_started" | "solve_started":
                if not part or part.is_turn:
                    part = self._begin(event, data["agent"])
                self._turns[step, event.turn] = Turn(data["agent"], event.at, data.get("model", ""))
                part.turns.append(self._turns[step, event.turn])
            case "text" | "tool" | "retry_started" if turn:
                _add(turn, event)
            case "trials_started" if turn:
                turn.folders.append(data["folder"])
            case "trials_ended" if turn and data["trials"]:
                turn.trials = data
            case "usage":
                for spent in filter(None, (part, turn)):
                    spent.add(data)
            case "turn_ended" | "solve_ended" if turn:
                del self._turns[step, event.turn]
                turn.ended_at = event.at
                if event.kind == "solve_ended":
                    turn.trials = {name: data[name] for name in ("passed", "valid", "trials")}
                else:
                    turn.error = data["error"]
                if part and part.is_turn:
                    _end(part, event.at)
                    if event.kind == "turn_ended" and data["outcome"] != "done":
                        part.outcome, part.error = data["outcome"], data["error"]
            case "checks_started" if not part or part.is_turn:
                self._begin(event)
            case "checks_ended" if part:
                del self._open[here]
                self._turns.pop((step, None), None)  # In v0.1.0, no event said that a turn had ended.
                _end(part, event.at)
                part.passed, part.problems = data["passed"], tuple(data["problems"])
                part.results = tuple(data.get("results", ()))
            case "call_saved":
                for other in self._parts:  # After `--redo`, a call can get the name of one that was deleted.
                    other.saved = "" if other.saved == data["folder"] else other.saved
                if last := self._last.get(here):
                    last.saved = data["folder"]
            case "call_stopped" if part:  # Otherwise its checks have ended, and they say why.
                del self._open[here]
                _end(part, part.ended_at or event.at)
                part.outcome, part.error = data["outcome"], data["error"]

    def _stop(self, at: float) -> None:
        """The run ends. What an item did when it was cut off did not fail, although each step says so."""
        if self._ended:
            return
        for part in self._parts:
            if part.run == self._run and (part.ended_at is None or (part.outcome == "failed" and not part.error)):
                _end(part, part.ended_at or at)
                part.outcome = "stopped"
        self._steps.clear()
        self._reusing.clear()
        self._open.clear()
        self._last.clear()
        self._turns.clear()
        self._ended = True

    def _begin(self, event: Event, agent: str = "", attempt: int = 0, attempts: int = 0) -> Part:
        step = event.step or ""
        self._steps.pop(step, None)
        number = 1 + sum(part.number > 0 for part in self._parts)
        part = Part(number, self._run, step, event.at, call=event.call, agent=agent, attempt=attempt, attempts=attempts)
        self._parts.append(part)
        self._open[step, event.call or event.turn] = part
        if event.call:
            self._last[step, event.call] = part
        return part

    def _end_step(self, step: str, at: float, outcome: Any) -> None:
        for here in [here for here in self._open if here[0] == step]:
            part = self._open.pop(here)
            if part.ended_at is None:
                _end(part, at)
                part.outcome = outcome
        # A step that only finds again what an earlier run did is no part of this one, unless its own code fails then.
        only_found = step in self._reusing and outcome != "failed"
        self._reusing.discard(step)
        if (started_at := self._steps.pop(step, None)) is not None and not only_found:
            self._parts.append(Part(0, self._run, step, started_at, at, outcome=outcome))


def _end(part: Part, at: float) -> None:
    part.ended_at = at
    for turn in part.turns:
        turn.ended_at = turn.ended_at or at


def _add(turn: Turn, event: Event) -> None:
    match event.kind:
        case "text" if turn.did and turn.did[-1].kind == "text":
            turn.did[-1].text += event.data["text"]
        case "text" | "tool":
            turn.did.append(Did(event.kind, event.data["text"], event.at))
        case "retry_started":
            turn.did.append(Did("retry", event.data["error"], event.at))


def spent_by_agent(parts: Sequence[Part]) -> dict[str, Spent]:
    """What each agent, LLM and solver of an item spent, over all its runs. The task's own solution uses no model."""
    spent: dict[str, Spent] = {}
    for turn in (turn for part in parts for turn in part.turns):
        each = spent.setdefault(turn.agent, Spent())
        each.tokens += turn.tokens
        each.cost_usd += turn.cost_usd
        each.some_cost_unknown |= turn.some_cost_unknown
    return {agent: each for agent, each in spent.items() if each != Spent()}
