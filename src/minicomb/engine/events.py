"""Events, and the run state made from them. The record stores events, and the page of a run draws the state."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

type Status = Literal["waiting", "running", "done", "rejected", "failed"]

type EventKind = Literal[
    "run_started",  # pipeline: str, only: list[str] that `--only` named, and items and changed: see `Plan`
    "item_started",
    "step_started",
    "step_ended",  # outcome: "done" | "rejected" | "failed"
    "call_reused",  # name: str
    "call_saved",  # folder: str, its name in `calls/`, in place of the one that the same call had before
    "call_stopped",  # name: str, of a loop, a `verify` or a `solve` that an error ended, outcome and error: see below
    "attempt_started",  # attempt: int, attempts: int, agent: str
    "turn_started",  # agent: str, the agent or LLM, model: str
    "turn_ended",  # agent: str, outcome and error: see below
    "text",  # text: str
    "tool",  # text: str
    "checks_started",
    "checks_ended",  # passed: bool, problems: list[str], results: list, as `Report.as_json` gives them
    "solve_started",  # agent: str, the solver, or "solution" for the task's own, model: str, or empty for that
    "trials_started",  # folder: str, in the record, where the trial runner writes
    "solve_ended",  # agent: str, passed: int, valid: int, trials: int
    "trials_ended",  # ended: int, so far, trials: int, in a `solve` that has several; both are 0 when none run any more
    "retry_started",  # retry: int, retries: int, wait_s: float, error: str
    "retry_ended",
    "usage",  # agent: str, whose turn or trials it was, input_tokens: int, output_tokens: int, cost_usd: float | None
    "item_ended",  # status: Status, reason: str | None
    "run_ended",
]
"""The outcome of a turn or a stopped call is "done", "rejected", "failed", or "stopped" when it was cancelled. The
error says what was wrong, or is None."""


@dataclass(frozen=True)
class Event:
    """Something that happened. `data` holds the fields listed beside its kind in `EventKind`."""

    kind: EventKind
    at: float
    """Seconds since the Unix epoch."""
    item: str | None = None
    step: str | None = None
    """The names of the steps around it, outermost first, such as `field_guide/draft`. A second call of the same step
    within the same parent is `draft#2`."""
    data: Mapping[str, Any] = field(default_factory=dict)
    call: str | None = None
    """The loop, `verify` or `solve` of that step in which it happened, such as `writer.work` or `verify#2`. A judge's
    turn belongs to the call whose checks asked it."""
    turn: int | None = None
    """Which turn or `solve` of the run it is about, because several can go on at once."""


@dataclass(frozen=True)
class Plan:
    """What a run does with the items that it was asked for."""

    items: list[str] = field(default_factory=list)
    """The IDs of those that it runs."""
    changed: list[str] = field(default_factory=list)
    """Those that ended before and stay as they are, although their folder has changed since then."""
    replaced: list[str] = field(default_factory=list)
    """Those of `items` that were done, so their results are gone until they are done again."""


@dataclass(frozen=True)
class Place:
    """Where an item is, or was when its run stopped."""

    step: str = ""
    agent: str = ""
    attempt: int = 0
    attempts: int = 0


@dataclass
class ItemState:
    id: str
    status: Status = "waiting"
    steps: list[str] = field(default_factory=list)
    """All the steps running now, outer ones too, in the order they started."""
    attempt: int = 0
    """The attempt that started last in a step that still runs, and how many its loop has. Both are 0 before a step's
    first loop, and once the checks of the attempt have ended."""
    attempts: int = 0
    retrying: str | None = None
    """The error being retried, while minicomb waits or tries again."""
    retry: int = 0
    """Which retry of that operation this is, or 0."""
    retries: int = 0
    """All the retries so far."""
    text: str = ""
    """The end of what has been written in this turn, at most 2,000 characters. A tool that the agent used is a line of
    its own, starting with `→ `."""
    trials: int = 0
    trials_ended: int = 0
    """How many trials a `solve` that runs now has, and how many of them have ended. Otherwise both are 0."""
    problems: tuple[str, ...] = ()
    """What the last checks found, in a step that still runs. For an item that was rejected, in the step that was."""
    checks: tuple[Mapping[str, Any], ...] = ()
    """What each of the last checks found, over all runs, as `Report.as_json` gives it."""
    attempts_used: int = 0
    """In all loops, over all runs."""
    reason: str | None = None
    """Why the item was rejected or failed."""
    reused: int = 0
    """The saved calls it reused."""
    started_at: float | None = None
    ended_at: float | None = None
    earlier_s: float = 0
    """How long it ran in the earlier runs of the record."""
    last_at: float | None = None
    """When something last happened in it, such as the use of a tool."""
    tokens: int = 0
    cost_usd: float = 0.0
    some_cost_unknown: bool = False
    """Whether the cost of a part was not reported, so that `cost_usd` may be too low."""
    agent: str = ""
    """The agent or LLM at work, or the solver that runs, in a step that still runs. It is empty while code runs that is
    none of them."""
    checking: bool = False
    """Whether checks run now, and no judge has its turn."""
    cut_off: Place | None = None
    """For an item that waits because its run stopped before it had ended."""
    _turns: dict[str | None, list[str]] = field(default_factory=dict, repr=False)
    _loops: dict[str | None, str] = field(default_factory=dict, repr=False)
    _checks: dict[str | None, bool] = field(default_factory=dict, repr=False)
    _attempts: dict[str | None, tuple[int, int]] = field(default_factory=dict, repr=False)
    _texts: dict[str | None, str] = field(default_factory=dict, repr=False)
    _retries: dict[str | None, tuple[str, int]] = field(default_factory=dict, repr=False)
    _trials: dict[str | None, tuple[int, int]] = field(default_factory=dict, repr=False)
    _problems: dict[str | None, tuple[str, ...]] = field(default_factory=dict, repr=False)
    """What each running step does, because steps can run at once: the agents that have their turn, the agent of a loop
    until its checks start, whether checks run, the attempt, the text, the retry, the trials and the problems. The item
    shows the last entry of each."""
    _rejected_for: tuple[str, ...] = field(default=(), repr=False)
    """The problems of the last step that was rejected, until something else starts."""
    place: Place = field(default=Place(), repr=False)
    """Where it is. A step that failed does not change this, because stopping a run makes every step fail."""

    def _apply(self, event: Event) -> None:
        data = event.data
        match event.kind:
            case "item_started":
                self.status = "running"
                self.started_at = event.at
            case "step_started":
                self.steps.append(event.step or "")
                self._attempts[event.step] = 0, 0
                self._rejected_for = ()
                self.place = Place(event.step or "")
            case "step_ended":
                self.steps = [step for step in self.steps if step != event.step]
                if data.get("outcome") == "rejected":
                    self._rejected_for = self._rejected_for or self._problems.get(event.step, ())
                if data.get("outcome") != "failed":
                    self.place = Place(event.step.rpartition("/")[0] if event.step else "")
                for doing in self._by_step():
                    doing.pop(event.step, None)
            case "call_reused":
                self.reused += 1
            case "attempt_started":
                self.attempts_used += 1
                _set_last(self._attempts, event.step, (data["attempt"], data["attempts"]))
                _set_last(self._loops, event.step, data["agent"])
                self._rejected_for = ()
                self.place = Place(event.step or "", data["agent"], data["attempt"], data["attempts"])
            case "turn_started" | "solve_started":
                _set_last(self._texts, event.step, "")
                _set_last(self._turns, event.step, [*self._turns.get(event.step, []), data["agent"]])
                if self._is_alone(event.step):
                    self.place = Place(event.step or "", data["agent"])
            case "turn_ended" | "solve_ended":
                if self._is_alone(event.step) and data.get("outcome", "done") == "done":
                    self.place = Place(event.step or "")
                turns = self._turns.pop(event.step, [])
                if data["agent"] in turns:
                    turns.remove(data["agent"])
                if turns:  # Judges can have their turns at the same time.
                    self._turns[event.step] = turns
                elif event.step not in self._loops:
                    self._texts.pop(event.step, None)
            case "text" | "tool":
                # A long command would push its own start out of the text, and what is left would look like a reply.
                text = data["text"] if event.kind == "text" else f"\n→ {' '.join(data['text'].split())[:500]}\n"
                self._texts[event.step] = (self._texts.get(event.step, "") + text)[-2000:]
            case "checks_started":
                self._loops.pop(event.step, None)
                self._checks[event.step] = True
            case "call_stopped":
                self._turns.pop(event.step, None)
                self._end_loop(event.step)
            case "checks_ended":
                self.checks = tuple(data.get("results", ()))
                if data.get("passed"):
                    self.place = Place(event.step or "")
                _set_last(self._problems, event.step, tuple(data["problems"]))
                self._end_loop(event.step)  # Or the next attempt starts at once.
            case "trials_ended":
                self._trials.pop(event.step, None)
                if data["trials"]:
                    self._trials[event.step] = data["trials"], data["ended"]
            case "retry_started":
                _set_last(self._retries, event.step, (data["error"], data["retry"]))
                self._texts.pop(event.step, None)  # A turn that is retried writes its text again.
                self.retries += 1
            case "retry_ended":
                self._retries.pop(event.step, None)
            case "usage":
                self.tokens += data["input_tokens"] + data["output_tokens"]
                self.cost_usd += data["cost_usd"] or 0
                self.some_cost_unknown |= data["cost_usd"] is None
            case "item_ended":
                self.status = data["status"]
                self.reason = data["reason"]
                self.ended_at = event.at
                self.steps.clear()
                for doing in self._by_step():
                    doing.clear()
            case _:
                return
        self.last_at = event.at
        self.attempt, self.attempts = next(reversed(self._attempts.values()), (0, 0))
        self.text = next(reversed(self._texts.values()), "")
        self.retrying, self.retry = next(reversed(self._retries.values()), (None, 0))
        self.trials, self.trials_ended = next(reversed(self._trials.values()), (0, 0))
        self.problems = next(reversed(self._problems.values()), ())
        if self.status == "rejected":
            self.problems = self._rejected_for
        turns = next(reversed(self._turns.values()), [])
        self.agent = turns[-1] if turns else next(reversed(self._loops.values()), "")
        self.checking = bool(self._checks) and not self.agent

    def _is_alone(self, step: str | None) -> bool:
        """Whether a turn or `solve` that starts or ends in this step belongs to no loop and no checks."""
        return step not in self._loops and step not in self._checks

    def _end_loop(self, step: str | None) -> None:
        self._loops.pop(step, None)
        self._checks.pop(step, None)
        self._attempts[step] = 0, 0
        if step not in self._turns:  # Another loop of the step may go on.
            self._texts.pop(step, None)

    def _by_step(self) -> tuple[dict[str | None, Any], ...]:
        texts = self._texts, self._retries, self._trials, self._problems
        return self._turns, self._loops, self._checks, self._attempts, *texts

    def seconds(self, now: float) -> float:
        """How long it has run, over all runs of the record, like its cost."""
        return self.earlier_s + (self.ended_at or now) - (self.started_at or self.ended_at or now)


def _set_last[T](doing: dict[str | None, T], step: str | None, value: T) -> None:
    """Set the entry of a step, and move it to the end."""
    doing.pop(step, None)
    doing[step] = value


@dataclass
class RunState:
    pipeline: str = ""
    items: dict[str, ItemState] = field(default_factory=dict)
    only: tuple[str, ...] = ()
    """The items that `--only` named in the last run, or none. If there are any, the exit code counts just these."""
    plan: Plan = field(default_factory=Plan)
    """That of the last run."""
    started_at: float | None = None
    ended_at: float | None = None
    models: dict[str, list[str]] = field(default_factory=dict)
    """The agents, LLMs and solvers that worked with each model, over all runs."""
    _earlier_s: float = 0
    _last_run_usd: float = 0
    _last_run_unknown: bool = False
    _last_at: float = field(default=0, repr=False, compare=False)
    """How long the earlier runs took, what the last one cost, and when something last happened, because a run that died
    has no end."""

    def seconds(self, now: float) -> float:
        """How long the pipeline has run, over all runs of the record."""
        return self._earlier_s + (self.ended_at or now) - (self.started_at or now)

    def last_run(self, now: float) -> tuple[float, float, bool] | None:
        """How many seconds and dollars the last run came to by itself, and whether some of its cost is unknown. None if
        it is the only one."""
        if not self._earlier_s:
            return None
        return self.seconds(now) - self._earlier_s, self._last_run_usd, self._last_run_unknown

    def apply(self, event: Event) -> None:
        """Update the state. An event kind it does not know changes nothing, so old readers survive new events.

        An item that is still running when a run ends was cut off, so it is `waiting` again. The same goes for one that
        an earlier run left behind when it died.
        """
        match event.kind:
            case "run_started":
                self._earlier_s = self.seconds(self._last_at)
                self._last_run_usd, self._last_run_unknown = 0, False
                self.pipeline = event.data["pipeline"]
                self.only = tuple(event.data["only"])
                replaced = [id for id in event.data["items"] if id in self.items and self.items[id].status == "done"]
                self.plan = Plan(event.data["items"], event.data.get("changed", []), replaced)
                self.started_at = event.at
                self.ended_at = None
                self._set_waiting([*self._running(), *event.data["items"]], self._last_at)
            case "run_ended":
                self.ended_at = event.at
                places = {id: self.items[id].place for id in self._running()}
                self._set_waiting(places, event.at)
                for id, place in places.items():
                    self.items[id].cut_off = place
            case _ if event.item in self.items:
                self.items[event.item]._apply(event)
                if model := event.data.get("model"):
                    agents = self.models.setdefault(model, [])
                    agents += [event.data["agent"]] if event.data["agent"] not in agents else []
                if event.kind == "usage":
                    self._last_run_usd += event.data["cost_usd"] or 0
                    self._last_run_unknown |= event.data["cost_usd"] is None
        self._last_at = event.at

    def _running(self) -> list[str]:
        return [id for id, item in self.items.items() if item.status == "running"]

    def _set_waiting(self, ids: Iterable[str], at: float) -> None:
        for id in ids:
            old = self.items.get(id, ItemState(id))
            self.items[id] = ItemState(
                id,
                earlier_s=old.seconds(at),
                checks=old.checks,
                attempts_used=old.attempts_used,
                tokens=old.tokens,
                cost_usd=old.cost_usd,
                some_cost_unknown=old.some_cost_unknown,
            )

    def count(self, status: Status) -> int:
        return sum(item.status == status for item in self.items.values())

    @property
    def tokens(self) -> int:
        return sum(item.tokens for item in self.items.values())

    @property
    def cost_usd(self) -> float:
        return sum(item.cost_usd for item in self.items.values())

    @property
    def some_cost_unknown(self) -> bool:
        return any(item.some_cost_unknown for item in self.items.values())


def fold(events: Iterable[Event]) -> RunState:
    """The state after `events`. When a record holds several runs of one command, the last `run_started` resets
    every item it names to `waiting`. What it used stays, because it was spent, and what its last checks found."""
    state = RunState()
    for event in events:
        state.apply(event)
    return state
