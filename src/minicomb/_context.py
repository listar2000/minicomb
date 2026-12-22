"""What a running step knows: the settings and plug-ins of its run, saving calls, events and retries.

Every function here is about the current call: the innermost step, loop, `verify`, `solve` or check that is running.
Python carries it into tasks, so calls started with `gather` know it too. Outside a run, they raise `MinicombError`.

When a call ends, the calls still running inside it are cancelled, and what it gave to `at_end` is closed.

This is everything that `checks`, `agent`, `rubric`, `sandbox` and `harbor` use. Only `step`, `record` and `runner` use
anything else in here.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import Any, Literal, overload

from minicomb.events import EventKind
from minicomb.protocols import Endpoint, Harness, Message, SandboxProvider, TrialRunner
from minicomb.settings import AgentSettings, LLMSettings, Settings
from minicomb.workspace import Workspace


def settings() -> Settings:
    """The run's settings, for the `run` and `sandbox` tables. For an agent or an LLM, use the two functions below."""
    raise NotImplementedError


def agent_settings(name: str) -> AgentSettings:
    """What `Settings.agent` gives. The current call and those around it then depend on its harness, model and
    options, so they are made again when one of these changes."""
    raise NotImplementedError


def llm_settings(name: str) -> LLMSettings:
    """What `Settings.llm` gives. The current call and those around it then depend on its model and options."""
    raise NotImplementedError


@overload
def plugin(kind: Literal["sandbox"], name: str) -> SandboxProvider: ...
@overload
def plugin(kind: Literal["endpoint"], name: str) -> Endpoint: ...
@overload
def plugin(kind: Literal["harness"], name: str) -> Harness: ...
@overload
def plugin(kind: Literal["trials"]) -> TrialRunner: ...
def plugin(kind, name="default"):
    """A plug-in, made once and then used for the whole run.

    `name` is the settings table of a sandbox or an endpoint, and what `AgentSettings.harness` says for a harness.
    There is only one trial runner. Raise `SettingsError` when it cannot be made.

    The completions of this endpoint are retried already. Nothing else is, so call it through `retrying`.
    """
    raise NotImplementedError


@dataclass(frozen=True)
class Start:
    """Where a loop that has run before goes on."""

    files: Workspace
    """The files after its last attempt. They belong to the record, so work on a fork."""
    attempts: int
    """The attempts it has used up. A loop that was rejected gets all of them again, so for it this is 0."""


type Reuse = Literal["always", "until_again", "never"]
"""How long a finished call is reused: always, until `--again rejected` starts its item again, or never. One that is
never reused is not saved."""


async def saved_call[T](
    name: str,
    ws: Workspace,
    arguments: Mapping[str, Any],
    body: Callable[[Start | None], Awaitable[T]],
    *,
    reuse: Callable[[T], Reuse] | None = None,
) -> T:
    """Make a call and save it, or reuse the saved one. docs/record.md says when a saved call is reused.

    `name` is its name in the record, such as `writer.work`. `arguments` holds everything else that the result depends
    on. Leave out the settings that `agent_settings` and `llm_settings` take care of, but not the `turn_timeout_s` of a
    solver. Both `arguments` and the value must be something that `_codec.encode` takes.

    `body` does the work and returns the value. It changes `ws` last, when nothing can fail any more. A `Reject` is
    saved as well, with its workspace. Any other error is not.

    Reusing a call gives `ws` the files it had after that call, and returns the value or raises the `Reject`.
    `reuse` says how long to do so, given the value: "until_again" for a `verify` that found problems, for example.
    Without `reuse` it is always.

    `body` gets a `Start` when the call was cut off after a `save_start`, or was rejected and its item now starts
    again. Otherwise it gets None.

    Inside a check or another saved call, `body` runs and nothing is saved.
    """
    raise NotImplementedError


def save_start(start: Start) -> None:
    """Save where the current call goes on if it is cut off after this. A loop does so after each attempt."""
    raise NotImplementedError


@contextmanager
def changing(ws: Workspace) -> Iterator[None]:
    """Mark `ws` as being changed in this block. Raise `WorkspaceBusy` when it already is, or when a folder in it or
    around it is."""
    raise NotImplementedError
    yield


@asynccontextmanager
async def inside_check() -> AsyncIterator[None]:
    """Make this block a call of its own, for running one check. Nothing in it is saved."""
    raise NotImplementedError
    yield


def at_end(close: Callable[[], Awaitable[None]]) -> None:
    """Await `close` when the current call ends, however it ends. It may have been closed before."""
    raise NotImplementedError


def remember(*messages: Message) -> None:
    """Add to the chat that is saved with the current call, or for a check, with the `verify` around it."""
    raise NotImplementedError


def emit(kind: EventKind, **data: Any) -> None:
    """Add an event of the current item and step. `EventKind` lists what `data` holds for each kind.

    Keys are replaced in all of it, even one that is split between two `text` events: the end of a text that could be
    the start of a key waits for the next event.
    """
    raise NotImplementedError


async def retrying[T](operation: Callable[[], Awaitable[T]]) -> T:
    """Await `operation()`, and do it again after a `TransientError`, as often as the settings say.

    The waits are events. After the last retry, raise the error. A `retrying` around this one lets that error through,
    so that retries do not multiply.
    """
    raise NotImplementedError
