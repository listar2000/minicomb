"""What an item did, one part after the other, made from the events of its record. The run state only says how things
stand now."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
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
class Turn(Spent):
    """One turn of an agent or an LLM, or all trials of a `solve`."""

    agent: str
    """For a `solve`, its solver."""
    started_at: float
    ended_at: float | None = None
    did: list[tuple[Literal["text", "tool", "retry"], str]] = field(default_factory=list)
    """What it wrote, the tools it used, and the errors that were retried."""
    trials: Mapping[str, int] | None = None
    """How many trials it has and how many `ended`, or once all have, how many `passed` and how many are `valid`."""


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
    """How its step ended, if that ended this part too. When the run was stopped, it is `stopped`."""

    @property
    def is_turn(self) -> bool:
        """Whether it is a turn or a `solve`, outside a loop and outside checks."""
        return bool(self.agent) and not self.attempt


class History:
    """The parts of an item, over all its runs."""

    def __init__(self, id: str, events: Iterable[Event] = ()) -> None:
        self.id = id
        self._parts: list[Part] = []
        self._run = 0
        self._ended = True
        self._steps: dict[str, float] = {}
        """When each step that runs now started, if nothing else happened in it yet."""
        self._open: dict[str, Part] = {}
        """The part of each step to which what happens now belongs."""
        self._last_at = 0.0
        for event in events:
            self.apply(event)

    @property
    def parts(self) -> list[Part]:
        """In the order they started."""
        return sorted(self._parts, key=lambda part: part.started_at)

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
        match event.kind:
            case "item_started":
                self._run += 1
                self._ended = False
            case "item_ended":
                self._ended = True
            case "step_started":
                self._steps.pop(step.rpartition("/")[0], None)
                self._steps[step] = event.at
            case "step_ended":
                self._end_step(step, event.at, data["outcome"])
            case "attempt_started":
                self._begin(event, data["agent"], data["attempt"], data["attempts"])
            case "turn_started" | "solve_started":
                part = self._open.get(step)
                if not part or part.is_turn:
                    part = self._begin(event, data["agent"])
                part.turns.append(Turn(data["agent"], event.at))
            case "text" | "tool" | "retry_started":
                if turn := self._turn(step):
                    _add(turn, "retry" if event.kind == "retry_started" else event.kind, data)
            case "trials_ended":
                if (turn := self._turn(step)) and data["trials"]:
                    turn.trials = data
            case "usage":
                part = self._open.get(step)
                for spent in (part, self._turn(step, data.get("agent"))):  # A record of v0.1.0 does not say whose.
                    if spent:
                        spent.add(data)
            case "turn_ended" | "solve_ended":
                if turn := self._turn(step, data["agent"]):
                    turn.ended_at = event.at
                    if event.kind == "solve_ended":
                        turn.trials = {name: data[name] for name in ("passed", "valid", "trials")}
                if (part := self._open.get(step)) and part.is_turn:
                    _end(part, event.at)
            case "checks_started":
                part = self._open.get(step)
                if not part or part.is_turn:
                    self._begin(event)
            case "checks_ended":
                if part := self._open.pop(step, None):
                    _end(part, event.at)
                    part.passed, part.problems = data["passed"], tuple(data["problems"])
                    part.results = tuple(data.get("results", ()))

    def _stop(self, at: float) -> None:
        """The run ends. What an item did when it was cut off did not fail, although each step says so."""
        if self._ended:
            return
        for part in self._parts:
            if part.run == self._run and (part.ended_at is None or part.outcome == "failed"):
                _end(part, part.ended_at or at)
                part.outcome = "stopped"
        self._steps.clear()
        self._open.clear()
        self._ended = True

    def _begin(self, event: Event, agent: str = "", attempt: int = 0, attempts: int = 0) -> Part:
        step = event.step or ""
        self._steps.pop(step, None)
        number = 1 + sum(part.number > 0 for part in self._parts)
        part = Part(number, self._run, step, event.at, agent=agent, attempt=attempt, attempts=attempts)
        self._parts.append(part)
        self._open[step] = part
        return part

    def _end_step(self, step: str, at: float, outcome: Any) -> None:
        if (part := self._open.pop(step, None)) and part.ended_at is None:
            _end(part, at)
            part.outcome = outcome
        if (started_at := self._steps.pop(step, None)) is not None:
            self._parts.append(Part(0, self._run, step, started_at, at, outcome=outcome))

    def _turn(self, step: str, agent: str | None = None) -> Turn | None:
        """The last turn in the step that has not ended. Judges can have theirs at the same time, so `agent` says
        whose."""
        part = self._open.get(step)
        running = [turn for turn in part.turns if turn.ended_at is None] if part else []
        return next((turn for turn in reversed(running) if agent in (None, turn.agent)), None)


def _end(part: Part, at: float) -> None:
    part.ended_at = at
    for turn in part.turns:
        turn.ended_at = turn.ended_at or at


def _add(turn: Turn, kind: Literal["text", "tool", "retry"], data: Mapping[str, Any]) -> None:
    if kind == "text" and turn.did and turn.did[-1][0] == "text":
        turn.did[-1] = "text", turn.did[-1][1] + data["text"]
    else:
        turn.did.append((kind, data["error"] if kind == "retry" else data["text"]))
