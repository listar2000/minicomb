"""What a running step knows: the settings and plug-ins of its run, saving calls, events and retries.

Every function here is about the current call: the innermost step, loop, `verify`, `solve` or check that is running.
Python carries it into tasks, so calls started with `gather` know it too. Outside a run, they raise `MinicombError`.

When a call ends, the calls still running inside it are cancelled, and what it gave to `at_end` is closed.

This is everything that `checks`, `agent`, `rubric`, `sandbox` and `harbor` use. `call` does most of the work.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Literal, overload
from weakref import WeakSet

from minicomb.engine.files.line import Command, run_command
from minicomb.engine.files.trees import Committed
from minicomb.engine.record.events import EventKind
from minicomb.engine.record.kept import SavedReply
from minicomb.engine.run.call import Call, Reuse, current_call, running_call
from minicomb.engine.run.plugins import spec_of as spec_of
from minicomb.engine.run.preflight import check_agent
from minicomb.engine.run.prices import price_of
from minicomb.engine.secrets import Secrets
from minicomb.errors import MinicombError, Reject, TransientError, told_by
from minicomb.patterns import Patterns
from minicomb.protocols import (
    Completion,
    CompletionRequest,
    DecisionRequest,
    Decisions,
    Harness,
    Message,
    SandboxProvider,
    Usage,
)
from minicomb.settings import AgentSettings, DeciderSettings, LLMSettings, ModelSettings, Settings
from minicomb.waiting import Repeat, in_thread
from minicomb.workspace import Ran, Workspace


def settings() -> Settings:
    """The run's settings, for the `run` and `sandbox` tables. For a model, use the functions below."""
    return current_call().run.settings


def agent_settings(name: str) -> AgentSettings:
    """What `Settings.agent` gives. The current call and those around it then depend on its harness, model and
    options, so they are made again when one of these changes."""
    current_call().uses.add(f"agent.{name}")
    return settings().agent(name)


def uses_service(name: str) -> None:
    """The current call and those around it then depend on its options and on the source of its classes."""
    current_call().uses.add(f"service.{name}")


def variables_for(agent: AgentSettings) -> dict[str, str]:
    """The variables of the agent's own sandbox: those in `env`, and those that `pass_env` names."""
    passed = current_call().run.plugins.passed
    return {**agent.env, **{name: passed[name] for name in agent.pass_env}}


def secrets() -> Secrets:
    """All keys of the run."""
    return current_call().run.record.secrets


async def check_works(agent: AgentSettings, url: str) -> None:
    """Raise `SettingsError` when the agent cannot work in its sandbox, with its model at `url`."""
    run = current_call().run
    await check_agent(agent, replace(run.settings.provider(agent.provider), url=url), run.plugins)


def llm_settings(name: str) -> LLMSettings:
    """What `Settings.llm` gives. The current call and those around it then depend on its model and options."""
    current_call().uses.add(f"llm.{name}")
    return settings().llm(name)


def decider_settings(name: str) -> DeciderSettings:
    """The same for `Settings.decider`."""
    current_call().uses.add(f"decider.{name}")
    return settings().decider(name)


@overload
def plugin(kind: Literal["sandbox"], name: str) -> SandboxProvider: ...
@overload
def plugin(kind: Literal["provider"], name: str) -> _RetryingEndpoint: ...
@overload
def plugin(kind: Literal["harness"], name: str) -> Harness: ...
@overload
def plugin(kind: Literal["service"], name: str) -> Any: ...
def plugin(kind, name):
    """A plug-in, made once and then used for the whole run.

    `name` is the settings table of a sandbox, what `AgentSettings.harness` says for a harness, and what `provider` says
    in the settings of an agent, an LLM or a decider.
    Raise `SettingsError` when it cannot be made.

    The requests to a provider are retried already. Nothing else is, so call it through `retrying`.
    """
    made = current_call().run.plugins.get(kind, name)
    return _RetryingEndpoint(made) if kind == "provider" else made


async def saved_call[T](
    name: str,
    ws: Workspace | None,
    arguments: Mapping[str, Any],
    body: Callable[[Any, SavedReply | None], Awaitable[T]],
    *,
    sees: Sequence[Patterns] = (None,),
    writes: Sequence[Patterns] = (),
    reuse: Callable[[T], Reuse] | None = None,
) -> T:
    """Make a call and save it, or reuse the saved one. docs/run/record.md says when a saved call is reused.

    `name` is its name in the record, such as `writer.work`. `arguments` holds everything that the result depends on
    besides the files. Leave out the settings that `agent_settings` and the like take care of, but not the
    `reply_timeout_s` of a solver. Both `arguments` and the value must be something that `codec.encode` takes. `sees`
    and `writes` say which files the call sees and may write, each list judged by itself. Raise `WorkspaceBusy` when a
    call that runs may write the same ones.

    `body(mine, start)` does the work and returns the value. `mine` is a workspace of its own, a copy of `ws` as it was
    when this was called, so await nothing before that. What `body` changed there lands on `ws` when it has returned. If
    it raises, `ws` stays as it was. A `Reject` is saved as well, and any other error is not. Without files of its own,
    a call has None for `ws`, and gets None for `mine`.

    `start` is None, except for a loop that goes on because it was cut off after a `save_reply`, or was rejected and its
    item now starts again. Then it is its last reply, and `mine` has the files of that.

    Reusing a call lands again what it changed, and returns the value or raises the `Reject`. `reuse` says how long to
    do so, given the value: "until_again" for a `verify` that found problems, for example. Without it, that is always.

    Inside a check or another saved call, `body` runs and nothing is saved.
    """
    call = current_call().open(name)
    call.given = arguments
    try:
        return await call.make(ws, arguments, body, sees=sees, writes=writes, reuse=reuse or (lambda _: "always"))
    except BaseException as error:
        if not is_in_check():
            outcome, told = ended_by(error)
            call.publish("call_stopped", name=name, outcome=outcome, error=told)
        raise


async def saved_command(ws: Workspace, command: Command) -> Ran:
    """What `Workspace.run` does: a saved call, but the step around it is still saved as one. A command that did not end
    with exit code 0 runs again with its step."""
    call = current_call().open("run", is_command=True)
    return await call.make(
        ws,
        {"command": command.command, "env": command.env, "sees": command.sees, "writes": command.writes},
        lambda mine, _: run_command(mine, command),
        sees=[command.sees, command.writes],
        writes=[command.writes],
        reuse=lambda ran: "never" if ran.exit_code else "always",
    )


def name_of_session(agent: AgentSettings, about: Any) -> str:
    """What `Call.name_session` gives in the current call."""
    return current_call().name_session(agent, about)


def found_reply() -> None:
    """Count a reply that a save had, so that the item is known to get further."""
    current_call().life.replies_found += 1


def may_go_on() -> bool:
    """Whether the agents of the current call, which has ended, may go on in their sessions later, because what ended it
    was a stop or an error that may pass."""
    return current_call().may_go_on


async def save_reply(mine: Workspace, attempts: int, text: str) -> None:
    """Save where the current loop goes on if it is cut off after this: with the files of `mine`, that many attempts
    used up, and the last message of its agent."""
    await current_call().save_reply(mine, attempts, text)


async def save_start(value: Any) -> None:
    """Save what `started` gives when the current call is cut off after this and starts again, in this run or a later
    one. As for a finished call, that has to be the same call, with the same files, arguments and settings."""
    await current_call().save_start(value)


def has_returned(value: Any) -> None:
    """Say that the current call has its value, so that it is saved also if it is cancelled from here on."""
    current_call().returned = (value,)


def started() -> Any:
    """What `save_start` saved last in the current call, or None."""
    return current_call().started()


def emit_commit(made: Committed) -> None:
    """Say in an event what became of the files in the current reply, or in a check. If nothing did, there is none."""
    current_call().emit_commit(made)


def on_made() -> Callable[[Committed], None]:
    """For a commit of the pipeline's own code, which is made only when somebody needs it: what writes the event then,
    in the name of the call that is running now. In a check there is none, because only what lands of it counts."""
    call, is_private = current_call(), is_in_check()
    return lambda made: None if is_private else call.publish("committed", **asdict(made))


def outlives_machine() -> None:
    """The current call needs nothing any more that is on the machine of its item, such as when it only waits for trials
    elsewhere. If the machine is lost from now on, the call can finish, and is saved, before the item starts again."""
    call = current_call()
    if call.key:
        call.life.let_finish(call)


@asynccontextmanager
async def kept_folder(group: str, name: str, again: Path | None = None) -> AsyncIterator[Path]:
    """A new folder in that of the item, such as `services/<service>/<name>-1`, for what another program writes in
    this block, or the one that it had before.

    So a person can look at it while the program runs, and also when the call is not saved. Nothing deletes it. Keys
    in it are replaced at the end of the block, so a crash can leave them there. Raise `MinicombError` when that is not
    allowed, as for files of root, which Docker leaves when the program was killed.
    """
    call = current_call()
    folder = again or await in_thread(call.item.new_folder_in, group, name)
    try:
        yield folder
    finally:
        try:
            await in_thread(call.run.record.secrets.clean_files, folder)
        except (OSError, asyncio.CancelledError) as error:
            if not isinstance(error, asyncio.CancelledError) or error.__cause__:  # The cause is why it failed.
                call.returned = ()  # What it returned may have files with a key.
            if isinstance(error, asyncio.CancelledError):
                raise
            raise MinicombError(f"{folder} may still hold a key, because minicomb cannot clean it: {error}") from error


@asynccontextmanager
async def inside_check() -> AsyncIterator[None]:
    """Make this block a call of its own, for running one check. Nothing in it is saved."""
    async with current_call().open(_CHECK).running():
        yield


_CHECK = "check"


def is_in_check() -> bool:
    """Whether a check runs this code, and no step that the check calls."""
    call: Call | None = current_call()
    while call and not call.is_step and call.name != _CHECK:
        call = call.around
    return call is not None and not call.is_step


def at_end(close: Callable[[], Awaitable[None]]) -> None:
    """Await `close` when the current call ends, however it ends. It may have been closed before."""
    call = current_call()
    call.check_running()
    call.closers.append(close)


def remember(*messages: Message) -> None:
    """Add to the session that is saved with the current call, or for a check, with the `verify` around it."""
    current_call().messages.extend(messages)


def keep_session(session: object, agent: str, entries: Sequence[Mapping[str, Any]]) -> None:
    """Save all of an agent's session so far, in the same place as `remember`. It replaces what was kept of
    `session`."""
    current_call().sessions[session] = agent, entries


def emit(kind: EventKind, **data: Any) -> None:
    """Add an event of the current item and step. `EventKind` lists what `data` holds for each kind.

    Keys are replaced in all of it, even one that is split between two `text` events: the end of a text that could be
    the start of a key waits for the next event that is not `usage`.
    """
    current_call().emit(kind, data)


def emit_usage(of: ModelSettings | str, usage: Usage, service: str = "") -> None:
    """Add a `usage` event for what an agent, LLM or decider spent, with an estimate when nobody said what it cost.
    What a `service` says counts as it is. If it spent something without an agent, it says of which model."""
    name, model = (service, of) if isinstance(of, str) else (of.name, of.model)
    cost_usd, is_estimate = usage.cost_usd, usage.is_estimate
    if cost_usd is None and not service and not isinstance(of, str):
        cost_usd = price_of(usage, model, settings().provider(of.provider).service)
        is_estimate = cost_usd is not None
    emit(
        "usage",
        agent=name,
        model=model,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_write_tokens=usage.cache_write_tokens,
        cost_usd=cost_usd,
        estimated=is_estimate and cost_usd is not None,
    )


def ended_by(error: BaseException) -> tuple[str, str | None]:
    """The outcome and the error for the event about what `error` ended."""
    if isinstance(error, asyncio.CancelledError):
        return "stopped", None
    return "rejected" if isinstance(error, Reject) else "failed", told_by(error)


async def retrying[T](operation: Callable[[], Awaitable[T]]) -> T:
    """Await `operation()`, and do it again after a `TransientError`, as often as the settings say.

    The waits are events. After the last retry, raise the error. A `retrying` around this one lets that error through,
    and one that was raised because of it, so that retries do not multiply.
    """
    call = current_call()
    call.join()

    async def once() -> T:
        await call.life.goes_on(call)
        return await operation()

    return await _retry(call, once)


def repeating(item: Call) -> Repeat:
    """The same for the history of an item, for work in any task. `item` is the call around all others. The waits are
    events of the current call, if there is one that still runs, or else of the item."""

    async def repeat[T](operation: Callable[[], Awaitable[T]]) -> T:
        call = running_call()
        return await _retry(call if call and call.life is item.life else item, operation)

    return repeat


async def _retry[T](call: Call, operation: Callable[[], Awaitable[T]]) -> T:
    handled = sys.exception()  # What the pipeline is dealing with, perhaps by asking someone else.
    limits = call.run.settings.run
    retry = 0
    try:
        while True:
            try:
                return await operation()
            except TransientError as error:
                if retry == limits.retries or _was_given_up(error, handled):
                    _given_up.add(error)
                    raise
                told = told_by(error)
            retry += 1
            wait_s = limits.retry_wait_s * 2 ** (retry - 1)
            call.emit("retry_started", {"retry": retry, "retries": limits.retries, "wait_s": wait_s, "error": told})
            await asyncio.sleep(wait_s)
    finally:
        if retry:
            call.emit("retry_ended", {})


_given_up: WeakSet[BaseException] = WeakSet()
"""The errors that came out of `retrying`."""


def _was_given_up(error: BaseException | None, handled: BaseException | None) -> bool:
    """Whether `error`, or one that led to it, came out of `retrying`. What led to `handled` does not count."""
    while error and error is not handled:
        if error in _given_up:
            return True
        error = error.__context__
    return False


class _RetryingEndpoint:
    """An endpoint whose requests are retried."""

    def __init__(self, endpoint: Any) -> None:
        self.url = endpoint.url
        self.key = endpoint.key
        self._endpoint = endpoint

    async def complete(self, request: CompletionRequest, *, on_text: Callable[[str], None] | None = None) -> Completion:
        return await retrying(lambda: self._endpoint.complete(request, on_text=on_text))

    async def decide(self, request: DecisionRequest) -> Decisions:
        return await retrying(lambda: self._endpoint.decide(request))
