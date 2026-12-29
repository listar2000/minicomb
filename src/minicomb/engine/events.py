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
    "run_stopping",  # the items are cancelled from here on, so what follows says how they end and not where they were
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


type _Call = tuple[str | None, str | None]
"""A step, and a call in it or None for what happens outside of any call. Both are named as in an event."""
type _Turn = tuple[str | None, str | None, int | None]
"""A step, a call in it and a turn in that. The events of v0.1.0 name only the step, so there it does one thing at a
time."""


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
    checking: bool = False
    """Whether it is at checks, and at no judge of theirs."""


@dataclass
class ItemState:
    id: str
    status: Status = "waiting"
    steps: list[str] = field(default_factory=list)
    """All the steps running now, outer ones too, in the order they started."""
    attempt: int = 0
    """The attempt of whoever is the `agent`, or if there is none, the last that started in a step that still runs, and
    how many its loop has. Both are 0 before a step's first loop, and once the checks of the attempt have ended."""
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
    none of them. Of several at once, it is the last one that is retried, or else the last one that started or had a
    trial end. The text, the retry and the trials belong to the same turn."""
    checking: bool = False
    """Whether checks run now, and no judge has its turn."""
    cut_off: Place | None = None
    """For an item that waits because its run stopped before it had ended."""
    _turns: dict[_Turn, str] = field(default_factory=dict, repr=False)
    _texts: dict[_Turn, str] = field(default_factory=dict, repr=False)
    _retries: dict[_Turn, tuple[str, int]] = field(default_factory=dict, repr=False)
    _trials: dict[_Turn, tuple[int, int]] = field(default_factory=dict, repr=False)
    """What goes on in each turn, because several can at once, also in one step: whose it is, the text, the retry and
    the trials."""
    _loops: dict[_Call, str] = field(default_factory=dict, repr=False)
    _checks: dict[_Call, bool] = field(default_factory=dict, repr=False)
    _attempts: dict[_Call, tuple[int, int]] = field(default_factory=dict, repr=False)
    """What goes on in each call: the agent of a loop until its checks start, whether checks run, and the attempt."""
    _problems: dict[str | None, tuple[str, ...]] = field(default_factory=dict, repr=False)
    """What the last checks found in each running step. The item shows the last entry."""
    _rejected_for: tuple[str, ...] = field(default=(), repr=False)
    """The problems of the last step that was rejected, until something else starts."""

    def _apply(self, event: Event) -> None:
        data = event.data
        call = event.step, event.call
        turn = *call, event.turn
        match event.kind:
            case "item_started":
                self.status = "running"
                self.started_at = event.at
            case "step_started":
                self.steps.append(event.step or "")
                self._attempts[event.step, None] = 0, 0
                self._rejected_for = ()
            case "step_ended":
                self.steps = [step for step in self.steps if step != event.step]
                problems = self._problems.pop(event.step, ())
                if data.get("outcome") == "rejected":
                    self._rejected_for = self._rejected_for or problems
                self._forget(event.step)
            case "call_reused":
                self.reused += 1
            case "attempt_started":
                self.attempts_used += 1
                _set_last(self._attempts, call, (data["attempt"], data["attempts"]))
                _set_last(self._loops, call, data["agent"])
                self._rejected_for = ()
            case "turn_started" | "solve_started":
                _set_last(self._texts, turn, "")
                _set_last(self._turns, turn, data["agent"])
            case "turn_ended" | "solve_ended":
                self._turns.pop(turn, None)
                if call not in self._loops:
                    self._texts.pop(turn, None)
            case "text" | "tool":
                # A long command would push its own start out of the text, and what is left would look like a reply.
                text = data["text"] if event.kind == "text" else f"\n→ {' '.join(data['text'].split())[:500]}\n"
                self._texts[turn] = (self._texts.get(turn, "") + text)[-2000:]
            case "checks_started":
                self._loops.pop(call, None)
                self._checks[call] = True
            case "call_stopped":
                self._forget(*call)
            case "checks_ended":
                self.checks = tuple(data.get("results", ()))
                _set_last(self._problems, event.step, tuple(data["problems"]))
                self._forget(*call)  # Or the next attempt starts at once.
            case "trials_ended":
                self._trials.pop(turn, None)
                if data["trials"]:
                    self._trials[turn] = data["trials"], data["ended"]
                    if turn in self._turns:
                        _set_last(self._turns, turn, self._turns[turn])
            case "retry_started":
                _set_last(self._retries, turn, (data["error"], data["retry"]))
                self._texts.pop(turn, None)  # A turn that is retried writes its text again.
                self.retries += 1
            case "retry_ended":
                self._retries.pop(turn, None)
            case "usage":
                self.tokens += data["input_tokens"] + data["output_tokens"]
                self.cost_usd += data["cost_usd"] or 0
                self.some_cost_unknown |= data["cost_usd"] is None
            case "item_ended":
                self.status = data["status"]
                self.reason = data["reason"]
                self.ended_at = event.at
                self.steps.clear()
                self._problems.clear()
                self._forget()
            case _:
                return
        self.last_at = event.at
        self.problems = next(reversed(self._problems.values()), ())
        if self.status == "rejected":
            self.problems = self._rejected_for
        self.attempt, self.attempts = next(reversed(self._attempts.values()), (0, 0))
        self.agent = next(reversed(self._loops.values()), "")
        shown = next(reversed(self._retries or self._turns or self._trials or self._texts), None)
        if shown:
            self.attempt, self.attempts = self._attempts.get(shown[:2], (0, 0))
            self.agent = self._turns.get(shown) or self._loops.get(shown[:2], "")
        self.text = self._texts.get(shown, "")
        self.retrying, self.retry = self._retries.get(shown, (None, 0))
        self.trials, self.trials_ended = self._trials.get(shown, (0, 0))
        self.checking = bool(self._checks) and not self.agent

    def whose(self, event: Event) -> str:
        """Who has the turn in which something happened."""
        return self._turns.get((event.step, event.call, event.turn), self.agent)

    @property
    def place(self) -> Place:
        """Where it is: in the turn that it shows, or else at which loop, checks or step."""
        steps = [(step, None) for step in self.steps]
        busy = next(reversed(self._retries or self._turns or self._loops or self._checks or steps), (None, None))
        return Place(busy[0] or "", self.agent, *self._attempts.get(busy[:2], (0, 0)), self.checking)

    def _forget(self, *of: str | None) -> None:
        """Forget what goes on in a step, or in a call of a step, or with nothing named, in all of them."""
        for each in (self._turns, self._texts, self._retries, self._trials, self._loops, self._checks, self._attempts):
            _drop(each, of)

    def seconds(self, now: float) -> float:
        """How long it has run, over all runs of the record, like its cost."""
        return self.earlier_s + (self.ended_at or now) - (self.started_at or self.ended_at or now)


def _set_last[K, V](entries: dict[K, V], key: K, value: V) -> None:
    """Set an entry, and move it to the end."""
    entries.pop(key, None)
    entries[key] = value


def _drop(entries: dict[Any, Any], start: tuple[str | None, ...]) -> None:
    """Remove the entries whose key begins like this."""
    for key in [key for key in entries if key[: len(start)] == start]:
        del entries[key]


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
    _stopped_at: dict[str, Place] = field(default_factory=dict, repr=False)
    """Where the items were that ran when the run began to stop."""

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
                self._stopped_at = {}
                self._set_waiting([*self._running(), *event.data["items"]], self._last_at)
            case "run_stopping":
                self._stopped_at = {id: self.items[id].place for id in self._running()}
            case "run_ended":
                self.ended_at = event.at
                places = {id: self._stopped_at.get(id, self.items[id].place) for id in self._running()}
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
