"""What the events of an item say that a later run needs: its saved calls, its sandboxes and its last save."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, NamedTuple

from minicomb.engine.trees import CommitId


class SavedReply(NamedTuple):
    """What a reply of a loop left."""

    base: CommitId
    """Where the loop began."""
    commit: CommitId
    attempts: int
    """The attempts used by then."""
    text: str
    """The last message of its agent."""


@dataclass(frozen=True)
class SavedCall:
    """A call in the record: one that finished, or one that was cut off and can go on. These are the data of the event
    `call_saved`. The files are in the history of the item."""

    folder: str
    """Its name in `calls/`, where `messages.json` is for a call that had some, and `sessions/` with a file for each
    agent whose harness gives its session. No other call of the item has the same."""
    name: str
    step: str
    key: str
    """A hash of its name, its arguments, the files that it could see and `Call.scope` of the step around it, and its
    number among equal calls there."""
    scope: str
    """`Call.scope` of a step that has saved commands, or empty. Only that step may reuse it, as another one could have
    the results of the same commands already."""
    uses: Mapping[str, str | None]
    """What it used in the settings, such as `agent.writer`, and a hash of the values that count."""
    outcome: Literal["done", "rejected", "cut off"]
    until_again: bool = False
    """Whether `--again rejected` makes it again."""
    base: CommitId | None = None
    end: CommitId | None = None
    """What it changed lies between these two. Both are None if it changed nothing. Of what a call left that raised a
    `Reject`, only the pipeline's own step has them, for the files of the item."""
    versions: Sequence[CommitId] = ()
    """The commits that `result` names."""
    replies: Sequence[SavedReply] = ()
    """Those of a loop, so that it can go on after one of them."""
    steps: Sequence[str] = ()
    """The names of the steps that ran in it, such as in a check, and that have no saved call of their own."""
    problems: Sequence[str] = ()
    rejection: str | None = None
    """The class of the `Reject`. `result` then holds its attributes."""
    result: Any = None
    """The value, as `codec` encodes it."""

    def commits(self) -> set[CommitId]:
        """All commits that it could need."""
        return {*self._needed(), *(commit for reply in self.replies for commit in reply[:2])}

    def all_steps(self) -> set[str]:
        """The names of the steps around it and in it."""
        return {*steps_in(self.step), *self.steps}

    def _needed(self) -> set[CommitId]:
        return {*self.versions, *filter(None, (self.base, self.end))}

    def left_with(self, there: Collection[CommitId]) -> SavedCall | None:
        """What can be reused of it if only the commits in `there` are left: all of it, or a loop that goes on after an
        earlier reply, or None."""
        replies = [reply for reply in self.replies if reply.base in there and reply.commit in there]
        if (self.outcome != "cut off" or not self.replies) and self._needed() <= {*there}:
            return replace(self, replies=replies)
        return self.cut_off(replies) if replies else None

    def cut_off(self, replies: Sequence[SavedReply]) -> SavedCall:
        """The same loop, as if it had been cut off after the last of `replies`."""
        nothing: Any = {"base": None, "end": None, "versions": (), "problems": (), "rejection": None, "result": None}
        return replace(self, outcome="cut off", until_again=False, replies=replies, **nothing)

    def after_restart(self, forgive: bool, redo: Collection[str]) -> SavedCall | None:
        """What is left of it when its item runs again without the calls in the steps that `redo` names. With
        `forgive`, a rejection does not count any more, but its loop can go on."""
        if not self.all_steps().isdisjoint(redo):
            return None
        if not (forgive and self.until_again):
            return self
        return self.cut_off([reply._replace(attempts=0) for reply in self.replies]) if self.replies else None


class Machine(NamedTuple):
    """Which sandbox provider has a sandbox or a save."""

    use: str
    options: Mapping[str, Any]
    """As in the settings, so that a later run can ask the same one."""


class Save(NamedTuple):
    """What a sandbox provider keeps of an item's history, and a hash of the settings of the machine that it is of."""

    id: str
    settings: str
    machine: Machine
    until: float
    """When it expires, in seconds since the Unix epoch."""


@dataclass
class Kept:
    steps: set[str] = field(default_factory=set)
    """The names of the steps that it called."""
    calls: dict[str, SavedCall] = field(default_factory=dict)
    """By their folder, in the order they were saved."""
    machines: dict[str, Machine] = field(default_factory=dict)
    """The sandboxes that nobody has stopped, as far as minicomb knows, by their ID."""
    save: Save | None = None
    service_folders: set[str] = field(default_factory=set)
    """Where services wrote, in the item's folder. No other call may write there, also when a folder is gone."""
    redone: int = 0
    """How often a run made again what had ended. No agent goes on in a session from before that."""

    def apply(self, kind: str, step: str | None, data: Mapping[str, Any]) -> None:
        match kind:
            case "step_started":
                self.steps |= steps_in(step or "")
            case "call_saved":
                self.calls.pop(data["folder"], None)
                call: Any = {**data, "step": step or "", "replies": [SavedReply(*reply) for reply in data["replies"]]}
                self.calls[data["folder"]] = SavedCall(**call)
            case "calls_gone":
                self.calls = self.without(data["commits"])
            case "service_files":
                self.service_folders.add(data["folder"])
            case "machine_runs":
                self.machines[data["id"]] = Machine(data["use"], data["options"])
            case "machine_stopped":
                self.machines.pop(data["id"], None)
            case "machine_saved":
                self.save = Save(data["save"], data["settings"], Machine(data["use"], data["options"]), data["until"])

    def restart(self, forgive: bool, redo: Collection[str]) -> None:
        left = {folder: call.after_restart(forgive, redo) for folder, call in self.calls.items()}
        self.calls = {folder: call for folder, call in left.items() if call}
        self.redone += bool(forgive or redo)

    def not_saved(self) -> set[str]:
        """The names of the steps that it called and that have no saved call left."""
        return self.steps.difference(*(call.all_steps() for call in self.calls.values()))

    def commits(self) -> set[CommitId]:
        return set().union(*(call.commits() for call in self.calls.values()))

    def without(self, gone: Collection[CommitId]) -> dict[str, SavedCall]:
        """The calls that can be reused without these commits."""
        there = self.commits() - {*gone}
        return {folder: left for folder, call in self.calls.items() if (left := call.left_with(there))}

    def expired(self, now: float) -> int:
        """How many finished calls and replies have to be made again, because the last save has expired."""
        if self.save is None or now < self.save.until:
            return 0
        return worth(self.calls.values()) - worth(self.without(self.commits()).values())


def worth(calls: Iterable[SavedCall]) -> int:
    """How many finished calls and replies they save an item that goes on."""
    return sum((call.outcome != "cut off") + len(call.replies) for call in calls)


def steps_in(path: str) -> set[str]:
    """The names of the steps in a path such as `field_guide/draft#2`."""
    return {part.partition("#")[0] for part in path.split("/")}
