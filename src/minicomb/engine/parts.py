"""What an item did, one part after the other, made from the events of its record. The run state only says how things
stand now."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from math import inf
from typing import Any, Literal

from minicomb.engine.events import Event, Spent, spent_in


@dataclass
class Did:
    """Something that an agent wrote, a tool that it used, what a decider answered, or an error that was retried."""

    kind: Literal["text", "tool", "decision", "retry"]
    text: str
    at: float
    """When it began."""


@dataclass
class Reply(Spent):
    """One reply of an agent or an LLM, one call of a service, or all that a decider answered in a part."""

    agent: str
    """For a service, the agent that it runs, or its own name."""
    started_at: float
    model: str = ""
    message: str = ""
    """What a session was told after its first reply."""
    ended_at: float | None = None
    did: list[Did] = field(default_factory=list)
    error: str | None = None
    """Why it has no whole reply."""
    told: str = ""
    """What a service said last about how it went."""
    folders: list[str] = field(default_factory=list)
    """Where in the item's folder a service wrote."""
    files: Mapping[str, Any] | None = None
    """What became of the files, as the event `committed` gives it, or None if it changed none."""


@dataclass
class Part(Spent):
    """An attempt of a loop with its checks. Outside a loop, it is a reply, a `verify`, a service, or all that a
    decider answered in a step. A step in which nothing of this happened is one too, but has no number."""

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
    """The agent, LLM, decider or solver at work, or nothing for checks alone."""
    attempt: int = 0
    attempts: int = 0
    """Both are 0 outside a loop."""
    replies: list[Reply] = field(default_factory=list)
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
    def is_reply(self) -> bool:
        """Whether it is a reply or a `solve`, outside a loop and outside checks."""
        return bool(self.agent) and not self.attempt


@dataclass(frozen=True)
class ItemVersion:
    """A version of the files of an item, and what made it."""

    id: str
    at: float
    run: int
    """As in `Part`."""
    by: Literal["input", "reply", "command", "check", "code", "landing"]
    """What made it: the item's own folder, a reply of an agent, a command, a check, the step's own code, or a landing.
    That is what a call brought beside what others had done meanwhile, or from an earlier run, or what a step wrote."""
    step: str
    call: str | None
    """What `Event.call` says."""
    agent: str
    """Whose reply it was, or for the landing of a loop, its agent."""
    part: Part | None
    """The part in which that was, if there is one. For a landing, it is the last one of the call."""
    parent: str | None
    """The version that this one follows, or None for the first one."""
    lands: str | None
    """For a landing, the last version of what landed, if that is another one."""
    files: Mapping[str, Mapping[str, Any]]
    """What the event says of the files `changed`, `added` and `deleted`: how many there are, and the first names."""


type _Key = tuple[str, str | int | tuple[str, str] | None]
"""A step, and a call or a reply in it."""


class Parts:
    """The parts of an item, over all its runs."""

    def __init__(self, id: str, events: Iterable[Event] = ()) -> None:
        self.id = id
        self.steps: dict[tuple[int, str], tuple[float, float]] = {}
        """When each step began and ended, by the run of the item and the step's name. One without an end has `inf`."""
        self.found: list[Part] = []
        """For each saved call that a run found again, what it did when it was made. A loop, a `verify` or a `solve` has
        the time at which it was found, and so does a step in `steps`."""
        self.put_back: dict[str, Mapping[str, Any]] = {}
        """For each step that changed files of the step around it which it does not write, their names. These changes
        ended with it."""
        self._versions: dict[str, ItemVersion] = {}
        self._parts: list[Part] = []
        self._run = 0
        self._ended = True
        self._steps: dict[str, float] = {}
        """When each step that runs now started, if nothing else happened in it yet."""
        self._reusing: set[str] = set()
        """The steps in which a saved call was found again."""
        self._open: dict[_Key, Part] = {}
        """The part to which what happens now in a call belongs, or in a reply outside any call."""
        self._last: dict[_Key, Part] = {}
        """The part that each call began last. It is saved after that has ended."""
        self._replies: dict[_Key, Reply] = {}
        """The replies that go on."""
        self._checking: set[_Key] = set()
        """The calls whose checks run."""
        for event in events:
            self.apply(event)

    @property
    def parts(self) -> list[Part]:
        """In the order they started."""
        return sorted(self._parts, key=lambda part: part.started_at)

    @property
    def versions(self) -> list[ItemVersion]:
        """In the order they were made. A check that says what it `sees` works on a copy with nothing else in it. What
        it makes there is no version of the item, but what lands of it is."""
        return [*self._versions.values()]

    @property
    def begun(self) -> list[Part]:
        """The steps that run now and in which nothing else happened yet, without the pipeline's own around them."""
        return [Part(0, self._run, step, at) for step, at in self._steps.items() if "/" in step]

    def apply(self, event: Event) -> None:
        """Update the parts, unless the event is about another item."""
        if event.item != self.id:
            return
        step, data = event.step or "", event.data
        # A decider has no replies, because one that is asked hundreds of times would fill the page with them.
        own = event.reply
        if own is None and event.kind in ("decided", "usage"):
            own = "decider", data.get("agent", "")  # No reply or call has such a name.
        here = step, event.call or own
        part, reply = self._open.get(here), self._replies.get((step, own))
        if event.kind == "checks_started":
            self._checking.add(here)
        elif event.kind == "checks_ended":
            self._checking.discard(here)
        elif event.kind == "committed":
            self._add_version(event, part, reply)
        match event.kind:
            case "item_started":
                self._stop(event.at)  # Its machine was lost.
                self._run += 1
                self._ended = False
            case "item_ended":
                self._ended = True
            case "item_stopped":
                self._stop(event.at)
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
            case "reply_started" | "service_started":
                if not part or part.is_reply:
                    part = self._begin(event, data["agent"])
                self._replies[step, event.reply] = Reply(
                    data["agent"], event.at, data["model"], data.get("message", "")
                )
                part.replies.append(self._replies[step, event.reply])
            case "decided":
                start = event.at - data["seconds"]
                part = part or self._begin(event, data["agent"], own=own)
                if not any(each is reply for each in part.replies):
                    reply = self._replies[step, own] = Reply(data["agent"], start, data["model"])
                    part.replies.append(reply)
                assert reply
                reply.did.append(Did("decision", data["text"], event.at))
                for each in (part, reply) if part.is_reply else (reply,):
                    each.started_at, each.ended_at = min(each.started_at, start), event.at
                if data["error"]:
                    reply.error = data["error"]
                    if part.is_reply:
                        part.outcome, part.error = "failed", data["error"]
            case "text" | "tool" | "retry_started" if reply:
                _add(reply, event)
            case "committed" if reply:
                reply.files = data
            case "committed" if not event.call and data["put_back"]["count"]:
                self.put_back[step] = data["put_back"]
            case "service_files" if reply:
                reply.folders.append(data["folder"])
            case "service_told" if reply:
                reply.told = data["text"]
            case "usage":
                for spent in filter(None, (part, reply)):
                    spent.add(spent_in(data))
            case "reply_ended" | "service_ended" if reply:
                del self._replies[step, event.reply]
                reply.ended_at = event.at
                if event.kind == "reply_ended":
                    reply.error = data["error"]
                if part and part.is_reply:
                    _end(part, event.at)
                    if event.kind == "reply_ended" and data["outcome"] != "done":
                        part.outcome, part.error = data["outcome"], data["error"]
            case "checks_started" if not part or part.is_reply:
                self._begin(event)
            case "checks_ended" if part:
                del self._open[here]
                _end(part, event.at)
                part.passed, part.problems = data["passed"], tuple(data["problems"])
                part.results = tuple(data["results"])
            case "call_saved":
                for other in self._parts:  # After `--redo`, a call can get the name of one that was deleted.
                    other.saved = "" if other.saved == data["folder"] else other.saved
                if last := self._last.get(here):
                    last.saved = data["folder"]
            case "call_stopped" if part:  # Otherwise its checks have ended, and they say why.
                del self._open[here]
                _end(part, part.ended_at or event.at)
                part.outcome, part.error = data["outcome"], data["error"]

    def _add_version(self, event: Event, part: Part | None, reply: Reply | None) -> None:
        """Add a version, if this is the first time that it is named."""
        data, step = event.data, event.step or ""
        checking = (step, event.call or event.reply) in self._checking
        if data["commit"] in self._versions or data["commit"] == data["parent"]:
            return
        if checking and data["parent"] not in self._versions:
            return
        by: Any = "code"
        if reply:
            by = "reply"
        elif checking:
            by = "check"
        elif not event.step:
            by = "input"
        elif not data["lands"] and re.fullmatch(r"run(#\d+)?", event.call or ""):
            by = "command"
        elif data["lands"] or event.call:  # A loop that goes on with its checks brings what an earlier run made.
            by, part = "landing", self._last.get((step, event.call)) if event.call else None
        agent = reply.agent if reply else part.agent if part and by == "landing" else ""
        files = {kind: data[kind] for kind in ("changed", "added", "deleted")}
        self._versions[data["commit"]] = ItemVersion(
            data["commit"], event.at, self._run, by, step, event.call, agent, part, data["parent"], data["lands"], files
        )

    def _stop(self, at: float) -> None:
        """The item was cut off. What it did then did not fail, although each step says so."""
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
        self._replies.clear()
        self._checking.clear()
        self._ended = True

    def _begin(
        self,
        event: Event,
        agent: str = "",
        attempt: int = 0,
        attempts: int = 0,
        own: tuple[str, str] | int | None = None,
    ) -> Part:
        step = event.step or ""
        self._steps.pop(step, None)
        number = 1 + sum(part.number > 0 for part in self._parts)
        part = Part(number, self._run, step, event.at, call=event.call, agent=agent, attempt=attempt, attempts=attempts)
        self._parts.append(part)
        self._open[step, event.call or (event.reply if own is None else own)] = part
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
    for reply in part.replies:
        reply.ended_at = reply.ended_at or at


def _add(reply: Reply, event: Event) -> None:
    match event.kind:
        case "text" if reply.did and reply.did[-1].kind == "text":
            reply.did[-1].text += event.data["text"]
        case "text" | "tool":
            reply.did.append(Did(event.kind, event.data["text"], event.at))
        case "retry_started":
            reply.did.append(Did("retry", event.data["error"], event.at))


def spent_by_agent(parts: Sequence[Part]) -> dict[str, Spent]:
    """What each agent, LLM, decider and solver of an item spent, over all its runs. The task's own solution uses no
    model."""
    spent: dict[str, Spent] = {}
    for reply in (reply for part in parts for reply in part.replies):
        spent.setdefault(reply.agent, Spent()).add(reply)
    return {agent: each for agent, each in spent.items() if each != Spent()}
