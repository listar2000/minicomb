"""Events, and the run state made from them. The record stores events, and the page of a run draws the state."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from minicomb.engine.kept import Kept, Machine

type Status = Literal["waiting", "running", "paused", "done", "rejected", "failed"]

type EventKind = Literal[
    "item_queued",  # by: str, an ID of the command that is going to run it, or empty when the item was made,
    # pipeline: str, rejected: bool, and redo: list[str], as given, and input: str, what the item starts from
    "item_started",  # it comes again when the item starts again after `machine_lost`
    "machine_runs",  # id: str, of a sandbox, use: str and options, of its provider
    "machine_stopped",  # id: str
    "machine_saved",  # save: str, settings: str, a hash of those of its machine, use: str and options, of its provider,
    # until: float, when it expires, and seconds: float, how long it took; what the machine had to do may have waited
    "save_failed",  # error: str; the save before is still there, and the next commit or the end of the item tries again
    "machine_lost",  # error: str, why it is lost; from then on nothing new starts, and then the item starts again
    "calls_gone",  # commits: list[str] that the last save did not have, count: int, of the finished calls and replies
    # that need them, so they are made again
    "step_started",
    "step_ended",  # outcome: "done" | "rejected" | "failed"
    "call_reused",  # name: str
    "call_saved",  # the fields of `kept.SavedCall`, in place of the one with the same folder
    "committed",  # the fields of `history.Committed`, where changed, added, deleted, put_back and left_out each have a
    # count: int and the first: list[str] of the names. An item begins with one that has no parent. Then there is one
    # for what became of the files in a reply, a command, a check or a step, and one for each commit of the pipeline's
    # own code. When a line lands, it may be a commit that an earlier event has named.
    "call_stopped",  # name: str, of a loop, a `verify` or a service that an error ended, outcome and error: see below
    "attempt_started",  # attempt: int, attempts: int, agent: str
    "reply_started",  # agent: str, the agent or LLM, model: str, and message: str, what a session was told after the
    # first reply, such as why a judge has to answer again. It is empty in a loop, where that is what its checks found.
    "reply_ended",  # agent: str, outcome and error: see below
    "decided",  # agent: str, the decider, model: str, seconds: float, how long the answers took, text: str, what it was
    # asked about and its answers, in short, and error: str | None, if one is missing or does not fit. It belongs to no
    # reply. Its `usage` comes next.
    "text",  # text: str, what a reply wrote within about a second, or for the screen of the command, each piece
    "tool",  # text: str
    "checks_started",
    "checks_ended",  # passed: bool, problems: list[str], results: list, as `Report.as_json` gives them
    "service_started",  # agent: str, the agent that a service runs, or the service, model: str, or empty for that
    "service_files",  # folder: str, in that of the item, where the service writes, and resumes: bool, whether a later
    # run goes on there
    "service_told",  # text: str, how it goes, in place of the last one
    "service_ended",  # returned: bool, or it broke off, as when the item was stopped, and may go on by itself
    "retry_started",  # retry: int, retries: int, wait_s: float, error: str
    "retry_ended",
    "usage",  # agent and model: str, whose reply or trials it was, input_tokens, output_tokens, cache_read_tokens and
    # cache_write_tokens: int, cost_usd: float | None, estimated: bool, whether the cost comes from public prices
    "item_ended",  # status: Status, reason: str | None, problems: list[str], and value, as `readable` gives it
    "item_stopping",  # it is cancelled from here on, so what follows says how its steps end and not where it was
    "item_stopped",  # how: "paused", when it has its last save and its machine has stopped, or whenever someone pauses
    # it while it does not run. Or "died" if its process did; then it is as old as what happened last. It ends a start
    # that has no `item_ended`
    # What a command tells only to its own screen. No record has these, and they name no item in `Event.item`:
    "items_chosen",  # the fields of `Plan`
    "item_left",  # id: str, of an item that was chosen, and that another command has taken since then
    "no_more_items",  # error: str, why several items in a row failed, so no more start
]
"""The outcome of a reply or a stopped call is "done", "rejected", "failed", or "stopped" when it was cancelled. The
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
    reply belongs to the call whose checks asked it."""
    reply: int | None = None
    """Which reply or `solve` of the run it is about, because several can go on at once."""


type _Call = tuple[str | None, str | None]
"""A step, and a call in it or None for what happens outside of any call. Both are named as in an event."""
type _Reply = tuple[str | None, str | None, int | None]
"""A step, a call in it or None as above, and a reply in that."""


@dataclass(frozen=True)
class Plan:
    """What a command does with the items that it was asked for."""

    items: list[str] = field(default_factory=list)
    """The IDs of those that it runs."""
    replaced: list[str] = field(default_factory=list)
    """Those of `items` that were done, so their output is gone until they are done again."""
    in_use: list[str] = field(default_factory=list)
    """Those that it would run if another command did not have them, or had not taken them since then."""


@dataclass(frozen=True)
class Place:
    """Where an item is, or was when it was stopped."""

    step: str = ""
    agent: str = ""
    attempt: int = 0
    attempts: int = 0
    checking: bool = False
    """Whether it is at checks, and at no judge of theirs."""


@dataclass(kw_only=True)
class Spent:
    """What a run or a part of it spent."""

    tokens: int = 0
    cost_usd: float = 0.0
    some_cost_unknown: bool = False
    """Whether nobody knows the cost of a part, so that `cost_usd` may be too low."""
    some_cost_estimated: bool = False
    """Whether a part of `cost_usd` comes from public prices, because the service did not say what it cost."""

    def add(self, other: Spent) -> None:
        self.tokens += other.tokens
        self.cost_usd += other.cost_usd
        self.some_cost_unknown |= other.some_cost_unknown
        self.some_cost_estimated |= other.some_cost_estimated


def spent_in(usage: Mapping[str, Any]) -> Spent:
    """What the data of a `usage` event says."""
    return Spent(
        tokens=usage["input_tokens"] + usage["output_tokens"],
        cost_usd=usage["cost_usd"] or 0,
        some_cost_unknown=usage["cost_usd"] is None,
        some_cost_estimated=usage.get("estimated", False),
    )


@dataclass
class ItemState(Spent):
    id: str
    status: Status = "waiting"
    steps: list[str] = field(default_factory=list)
    """All the steps running now, outer ones too, in the order they started."""
    attempt: int = 0
    """The attempt that is shown, and how many its loop has. Both are 0 outside a loop, and once the checks of the
    attempt have ended."""
    attempts: int = 0
    retrying: str | None = None
    """The error being retried, while minicomb waits or tries again."""
    retry: int = 0
    """Which retry of that operation this is, or 0."""
    retries: int = 0
    """All the retries so far."""
    text: str = ""
    """The end of what has been written in this reply, at most 2,000 characters. A tool that the agent used is a line of
    its own, starting with `→ `."""
    told: str = ""
    """What the service that is shown says about how it goes, and what others say that work at the same time."""
    waits_outside: bool = False
    """Whether a service works for it, also when something beside it is shown."""
    problems: tuple[str, ...] = ()
    """What the last checks found, in a step that still runs. For an item that was rejected, the problems of its
    `Reject`."""
    checks: tuple[Mapping[str, Any], ...] = ()
    """What each of the last checks found, over all runs, as `Report.as_json` gives it."""
    attempts_used: int = 0
    """In all loops, over all runs."""
    reason: str | None = None
    """Why the item was rejected or failed."""
    ended: Mapping[str, Any] = field(default_factory=dict)
    """What `item_ended` said, unless it runs again since then."""
    input: str = ""
    """What it starts from, as `Entry.in_short` gives it."""
    kept: Kept = field(default_factory=Kept)
    reused: int = 0
    """The saved calls it reused."""
    started_at: float | None = None
    ended_at: float | None = None
    ran_before: tuple[tuple[float, float], ...] = ()
    """When it began and ended each time that it ran before."""
    used_s: float = 0
    """How much of its `item_timeout_s` earlier starts used up: until its pipeline had ended or it was stopped, without
    the last save and without bringing its files here. After an end, it has all of it again."""
    machines_lost: int = 0
    """How often it started again because its machine had ended, over all runs."""
    unsaved: str = ""
    """Why the last save of its machine failed, or why the machine was lost before it."""
    last_at: float | None = None
    """When something last happened in it, such as the use of a tool."""
    agent: str = ""
    """The agent or LLM at work, or the solver that runs. It is empty while code runs that is none of them.

    Of several at once, it is the last one that is retried, or else the last one that started or whose service told
    something. The attempt, the text, the retry, what was told and the place belong to the same reply. While nobody
    replies, they belong to the checks that started last, or else to the loop or step that did."""
    checking: bool = False
    """Whether checks run now, and no judge replies."""
    place: Place = Place()
    """Where it is."""
    cut_off: Place | None = None
    """For an item that is paused or waits because it was stopped before it had ended."""
    died: bool = False
    """Whether it was cut off because its process died, also if someone has paused it since."""
    left_services: dict[str, bool] = field(default_factory=dict)
    """The folders of the services that worked for it when its process died, and whether a later run can go on there.
    They may still be working, until one has gone on there and returned."""
    pauses: int = 0
    """How often it was paused, also when it was already."""
    pipeline: str = ""
    queued_by: str = ""
    """The command that is going to run it, or did so last."""
    models: dict[str, list[str]] = field(default_factory=dict)
    """The agents, LLMs and solvers that worked with each model, over all runs."""
    without_price: list[str] = field(default_factory=list)
    """The models for which there is no public price, although it was needed. What they cost is not counted."""
    _since: float | None = field(default=None, repr=False)
    """When what `used_s` counts began, while that goes on."""
    _stopping: Place | None = field(default=None, repr=False)
    """Where it was when it began to stop."""
    _replies: dict[_Reply, str] = field(default_factory=dict, repr=False)
    _texts: dict[_Reply, str] = field(default_factory=dict, repr=False)
    _retries: dict[_Reply, tuple[str, int]] = field(default_factory=dict, repr=False)
    _told: dict[_Reply, str] = field(default_factory=dict, repr=False)
    """What goes on in each reply, because several can at once, also in one step: whose it is, the text, the retry and
    what a service told."""
    _services: dict[_Reply, tuple[str, bool]] = field(default_factory=dict, repr=False)
    """Where the service of a reply writes, and whether a later run can go on there."""
    _loops: dict[_Call, str] = field(default_factory=dict, repr=False)
    _checks: dict[_Call, bool] = field(default_factory=dict, repr=False)
    _attempts: dict[_Call, tuple[int, int]] = field(default_factory=dict, repr=False)
    """What goes on in each call: the agent of a loop until its checks start, whether checks run, and the attempt."""
    _problems: dict[str | None, tuple[str, ...]] = field(default_factory=dict, repr=False)
    """What the last checks found in each running step. The item shows the last entry."""

    def _apply(self, event: Event) -> None:
        data = event.data
        call = event.step, event.call
        reply = *call, event.reply
        self.kept.apply(event.kind, event.step, data)
        if model := data.get("model"):
            agents = self.models.setdefault(model, [])
            agents += [data["agent"]] if data["agent"] not in agents else []
        match event.kind:
            case "item_started":
                self.ran_before = self.ran(event.at)  # With the time until its machine was lost.
                self.status = "running"
                self.started_at = event.at
                self._stop_clock(event.at)
                self._since = event.at
                self.steps.clear()  # What went on before its machine was lost.
                self._problems.clear()
                self._forget()
                self.unsaved = ""
            case "machine_saved":
                self.unsaved = ""
            case "save_failed" | "machine_lost":  # What came after the last save is gone with the machine too.
                self.unsaved = data["error"] or "it gave no reason"
                self.machines_lost += event.kind == "machine_lost"
            case "step_started":
                self.steps.append(event.step or "")
                self._attempts[event.step, None] = 0, 0
            case "step_ended":
                self.steps = [step for step in self.steps if step != event.step]
                self._problems.pop(event.step, None)
                self._forget(event.step)
                if "/" not in (event.step or ""):  # The pipeline itself.
                    self._stop_clock(event.at)
            case "call_reused":
                self.reused += 1
            case "attempt_started":
                self.attempts_used += 1
                _set_last(self._attempts, call, (data["attempt"], data["attempts"]))
                _set_last(self._loops, call, data["agent"])
            case "reply_started" | "service_started":
                if event.kind == "service_started":
                    self._told[reply] = ""
                _set_last(self._texts, reply, "")
                _set_last(self._replies, reply, data["agent"])
            case "reply_ended" | "service_ended":
                self._replies.pop(reply, None)
                self._told.pop(reply, None)
                folder, _ = self._services.pop(reply, ("", False))
                if data.get("returned"):
                    self.left_services.pop(folder, None)
                if call not in self._loops:
                    self._texts.pop(reply, None)
            case "text" | "tool":
                # A long command would push its own start out of the text, and what is left would look like a reply.
                text = data["text"] if event.kind == "text" else f"\n→ {' '.join(data['text'].split())[:500]}\n"
                self._texts[reply] = (self._texts.get(reply, "") + text)[-2000:]
            case "checks_started":
                self._loops.pop(call, None)
                self._checks[call] = True
            case "call_stopped":
                self._forget(*call)
            case "checks_ended":
                self.checks = tuple(data.get("results", ()))
                _set_last(self._problems, event.step, tuple(data["problems"]))
                self._forget(*call)  # Or the next attempt starts at once.
            case "service_files":
                self._services[reply] = data["folder"], data["resumes"]
            case "service_told":
                self._told[reply] = data["text"]
                _set_last(self._replies, reply, self._replies[reply])
            case "retry_started":
                _set_last(self._retries, reply, (data["error"], data["retry"]))
                self._texts.pop(reply, None)  # A reply that is retried writes its text again.
                self.retries += 1
            case "retry_ended":
                self._retries.pop(reply, None)
            case "usage":
                spent = spent_in(data)
                self.add(spent)
                if model and spent.tokens and spent.some_cost_unknown and model not in self.without_price:
                    self.without_price.append(model)
            case "item_stopping":
                self._stopping = self._stopping or self.place  # Ctrl-C can come during a pause.
                self._stop_clock(event.at)
            case "item_ended":
                self.status = data["status"]
                self.reason = data["reason"]
                self.ended = data
                self.ended_at = event.at
                self.used_s, self._since = 0, None
                self.steps.clear()
                self._problems = {None: tuple(data.get("problems", ()))}
                self._forget()
            case _:
                return
        self.last_at = event.at
        self.problems = next(reversed(self._problems.values()), ())
        steps = [(step, None) for step in self.steps]
        busy = self._retries or self._replies or self._checks or self._attempts or steps
        shown = next(reversed(busy), (None, None))
        self.agent = self._replies.get(shown) or self._loops.get(shown[:2], "")
        self.attempt, self.attempts = self._attempts.get(shown[:2], (0, 0))
        self.text = next((text for reply, text in self._texts.items() if reply[: len(shown)] == shown), "")
        self.retrying, self.retry = self._retries.get(shown, (None, 0))
        told = [(self._replies[each], text) for each, text in self._told.items() if text and shown in self._told]
        self.told = ", ".join(text if len(self._told) == 1 else f"{who}: {text}" for who, text in told)
        self.waits_outside = bool(self._told)
        self.checking = shown[:2] in self._checks and not self.agent
        self.place = Place(shown[0] or "", self.agent, self.attempt, self.attempts, self.checking)

    def on_their_own(self) -> dict[str, bool]:
        """Those of `left_services` for which no command waits now."""
        waited_for = {folder for folder, _ in self._services.values()}
        return {folder: resumes for folder, resumes in self.left_services.items() if folder not in waited_for}

    def whose(self, event: Event) -> str:
        """Whose reply it was in which something happened."""
        return self._replies.get((event.step, event.call, event.reply), self.agent)

    def _waiting(self, at: float) -> ItemState:
        """The same item, waiting to run again: with what it spent, and what its last checks found."""
        self._stop_clock(at)
        waiting = ItemState(
            self.id,
            input=self.input,
            ran_before=self.ran(at),
            used_s=self.used_s,
            checks=self.checks,
            attempts_used=self.attempts_used,
            machines_lost=self.machines_lost,
            unsaved=self.unsaved,
            kept=self.kept,
            pipeline=self.pipeline,
            queued_by=self.queued_by,
            left_services=self.left_services | dict(self._services.values()),
            pauses=self.pauses,
            models=self.models,
            without_price=self.without_price,
        )
        waiting.add(self)
        return waiting

    def _stop_clock(self, at: float) -> None:
        if self._since is not None:
            self.used_s += max(at - self._since, 0)  # A clock can be set back.
            self._since = None

    def _forget(self, *of: str | None) -> None:
        """Forget what goes on in a step, or in a call of a step, or with nothing named, in all of them."""
        for each in (self._replies, self._texts, self._retries, self._told, self._loops, self._checks, self._attempts):
            _drop(each, of)

    def ran(self, now: float) -> tuple[tuple[float, float], ...]:
        """When it began and ended each time that it ran. One that is running ends `now`."""
        start = self.started_at  # A clock can be set back.
        return (*self.ran_before, *([(start, max(start, self.ended_at or now))] if start else []))

    def seconds(self, now: float) -> float:
        """How long it has run in all, like its cost."""
        return sum(end - start for start, end in self.ran(now))


def _set_last[K, V](entries: dict[K, V], key: K, value: V) -> None:
    """Set an entry, and move it to the end."""
    entries.pop(key, None)
    entries[key] = value


def _drop(entries: dict[Any, Any], start: tuple[str | None, ...]) -> None:
    """Remove the entries whose key begins like this."""
    for key in [key for key in entries if key[: len(start)] == start]:
        del entries[key]


def covered(times: Iterable[tuple[float, float]]) -> float:
    """How many seconds lie in any of these times, which may overlap. Each has its start and its end."""
    total = until = 0.0
    for start, end in sorted(times):
        total += max(end - max(until, start), 0)
        until = max(until, end)
    return total


@dataclass
class RunState:
    """The items of a run, or those that a command was asked for. All else that it says of the run is added up from
    them."""

    items: dict[str, ItemState] = field(default_factory=dict)
    plan: Plan | None = None
    """That of the command to which this state belongs. Like `no_more`, it is not in the record."""
    no_more: str | None = None
    """Why the last items failed, if no more items started after that."""

    def apply(self, event: Event) -> None:
        """Update the state. An event kind it does not know changes nothing, so old readers survive new events."""
        match event.kind:
            case "items_chosen":
                self.plan = Plan(**event.data)
                for id in self.plan.in_use:
                    self.items.pop(id, None)
            case "item_left" if self.plan:
                self.items.pop(event.data["id"], None)
                self.plan = replace(self.plan, in_use=[*self.plan.in_use, event.data["id"]])
            case "no_more_items":
                self.no_more = event.data["error"]
            case _ if event.item:
                item = self.items.setdefault(event.item, ItemState(event.item))
                if event.kind == "item_queued":
                    given = event.data
                    item.kept.restart(item.status == "rejected" and given["rejected"], given["redo"])
                    item = self.items[item.id] = item._waiting(event.at)
                    item.pipeline, item.queued_by = given["pipeline"], given["by"]
                    item.input = given.get("input", item.input)
                elif event.kind == "item_stopped" and not item.ended:
                    stopped = self.items[item.id] = item._waiting(event.at)
                    if event.data["how"] == "paused":
                        stopped.status = "paused"
                        stopped.pauses += 1
                    stopped.cut_off = item._stopping or item.place if item.status == "running" else item.cut_off
                    stopped.died = item.died or event.data["how"] == "died"
                else:
                    item._apply(event)

    @property
    def pipeline(self) -> str:
        return next((item.pipeline for item in self.items.values() if item.pipeline), "")

    @property
    def started_at(self) -> float | None:
        """When its first item began."""
        return min((start for item in self.items.values() for start, _ in item.ran(0)), default=None)

    def seconds(self, now: float) -> float:
        """How long any of its items ran."""
        return covered(time for item in self.items.values() for time in item.ran(now))

    @property
    def models(self) -> dict[str, list[str]]:
        """The agents, LLMs and solvers that worked with each model."""
        models: dict[str, dict[str, None]] = {}
        for item in self.items.values():
            for model, agents in item.models.items():
                models.setdefault(model, {}).update(dict.fromkeys(agents))
        return {model: [*agents] for model, agents in models.items()}

    @property
    def without_price(self) -> list[str]:
        """The models for which there is no public price, although it was needed. What they cost is not counted."""
        return [*dict.fromkeys(model for item in self.items.values() for model in item.without_price)]

    @property
    def machines(self) -> dict[str, dict[str, Machine]]:
        """The sandboxes of each item that nobody has stopped."""
        return {id: item.kept.machines for id, item in self.items.items() if item.kept.machines}

    def count(self, status: Status) -> int:
        return sum(item.status == status for item in self.items.values())

    @property
    def spent(self) -> Spent:
        return total(self.items.values())

    @property
    def tokens(self) -> int:
        return self.spent.tokens

    @property
    def cost_usd(self) -> float:
        return self.spent.cost_usd

    @property
    def some_cost_unknown(self) -> bool:
        return self.spent.some_cost_unknown


def total(parts: Iterable[Spent]) -> Spent:
    spent = Spent()
    for part in parts:
        spent.add(part)
    return spent


def fold(events: Iterable[Event]) -> RunState:
    """The state after `events`. Those of one item have to be in their order."""
    state = RunState()
    for event in events:
        state.apply(event)
    return state
