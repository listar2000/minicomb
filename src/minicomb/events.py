"""Events, and the run state made from them. The record stores events, and the display draws the state."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

type Status = Literal["waiting", "running", "done", "rejected", "failed"]

type EventKind = Literal[
    "run_started",  # pipeline: str, items: list[str] that this run starts, only: list[str] that `--only` named
    "item_started",
    "step_started",
    "step_ended",  # outcome: "done" | "rejected" | "failed"
    "call_reused",  # name: str
    "attempt_started",  # attempt: int, attempts: int, agent: str
    "turn_started",  # agent: str, the agent or LLM
    "text",  # text: str
    "tool",  # text: str
    "checks_ended",  # passed: bool, problems: list[str]
    "retry_started",  # retry: int, retries: int, wait_s: float, error: str
    "retry_ended",
    "usage",  # input_tokens: int, output_tokens: int, cost_usd: float | None
    "item_ended",  # status: Status, reason: str | None
    "run_ended",
]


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


@dataclass
class ItemState:
    id: str
    status: Status = "waiting"
    steps: list[str] = field(default_factory=list)
    """All the steps running now, outer ones too, in the order they started."""
    attempt: int = 0
    """The attempt of the loop that started last, and how many it has. Both are 0 before a step's first loop."""
    attempts: int = 0
    retrying: str | None = None
    """The error being retried, while minicomb waits or tries again."""
    retry: int = 0
    """Which retry of that operation this is, or 0."""
    retries: int = 0
    """All the retries so far."""
    text: str = ""
    """The end of what has been written in this turn, at most 2,000 characters."""
    problems: tuple[str, ...] = ()
    """What the last checks found."""
    reason: str | None = None
    """Why the item was rejected or failed."""
    reused: int = 0
    """The saved calls it reused."""
    started_at: float | None = None
    ended_at: float | None = None
    tokens: int = 0
    cost_usd: float = 0.0


@dataclass
class RunState:
    pipeline: str = ""
    items: dict[str, ItemState] = field(default_factory=dict)
    only: tuple[str, ...] = ()
    """The items that `--only` named in the last run, or none. If there are any, the exit code counts just these."""
    started_at: float | None = None
    ended_at: float | None = None

    def apply(self, event: Event) -> None:
        """Update the state. An event kind it does not know changes nothing, so old readers survive new events."""
        raise NotImplementedError

    def count(self, status: Status) -> int:
        return sum(item.status == status for item in self.items.values())

    @property
    def tokens(self) -> int:
        return sum(item.tokens for item in self.items.values())

    @property
    def cost_usd(self) -> float:
        return sum(item.cost_usd for item in self.items.values())


def fold(events: Iterable[Event]) -> RunState:
    """The state after `events`. When a record holds several runs of one command, the last `run_started` resets
    every item it names to `waiting`. Only its tokens and cost stay, because they were spent."""
    raise NotImplementedError
