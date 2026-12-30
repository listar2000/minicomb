"""What a running step knows: the settings and plug-ins of its run, saving calls, events and retries.

Every function here is about the current call: the innermost step, loop, `verify`, `solve` or check that is running.
Python carries it into tasks, so calls started with `gather` know it too. Outside a run, they raise `MinicombError`.

When a call ends, the calls still running inside it are cancelled, and what it gave to `at_end` is closed.

This is everything that `checks`, `agent`, `rubric`, `sandbox` and `harbor` use. `call` does most of the work.
"""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal, overload
from weakref import WeakSet

from minicomb.engine.call import Call, Reuse, Start, current_call
from minicomb.engine.call import in_thread as in_thread
from minicomb.engine.call import to_the_end as to_the_end
from minicomb.engine.events import EventKind
from minicomb.engine.plugins import spec_of as spec_of
from minicomb.engine.preflight import check_agent
from minicomb.engine.prices import price_of
from minicomb.errors import MinicombError, Reject, TransientError, WorkspaceBusy
from minicomb.protocols import (
    Completion,
    CompletionRequest,
    Endpoint,
    Harness,
    Message,
    SandboxProvider,
    TrialRunner,
    Usage,
)
from minicomb.settings import AgentSettings, LLMSettings, Settings
from minicomb.workspace import Workspace


def settings() -> Settings:
    """The run's settings, for the `run` and `sandbox` tables. For an agent or an LLM, use the two functions below."""
    return current_call().run.settings


def agent_settings(name: str) -> AgentSettings:
    """What `Settings.agent` gives. The current call and those around it then depend on its harness, model and
    options, so they are made again when one of these changes."""
    current_call().uses.add(f"agent.{name}")
    return settings().agent(name)


def variables_for(agent: AgentSettings) -> dict[str, str]:
    """The variables of the agent's own sandbox: those in `env`, and those that `pass_env` names."""
    passed = current_call().run.plugins.passed
    return {**agent.env, **{name: passed[name] for name in agent.pass_env}}


def check_works(agent: AgentSettings, url: str) -> None:
    """Raise `SettingsError` when the agent cannot work in its sandbox, with its model at `url`."""
    run = current_call().run
    check_agent(agent, replace(run.settings.provider(agent.provider), url=url), run.plugins)


def llm_settings(name: str) -> LLMSettings:
    """What `Settings.llm` gives. The current call and those around it then depend on its model and options."""
    current_call().uses.add(f"llm.{name}")
    return settings().llm(name)


@overload
def plugin(kind: Literal["sandbox"], name: str) -> SandboxProvider: ...
@overload
def plugin(kind: Literal["provider"], name: str) -> Endpoint: ...
@overload
def plugin(kind: Literal["harness"], name: str) -> Harness: ...
@overload
def plugin(kind: Literal["trials"]) -> TrialRunner: ...
def plugin(kind, name="default"):
    """A plug-in, made once and then used for the whole run.

    `name` is the settings table of a sandbox, what `AgentSettings.harness` says for a harness, and what `provider` says
    in the settings of an agent or an LLM.
    There is only one trial runner. Raise `SettingsError` when it cannot be made.

    The completions of a provider are retried already. Nothing else is, so call it through `retrying`.
    """
    made = current_call().run.plugins.get(kind, name)
    return _RetryingEndpoint(made) if kind == "provider" else made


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
    solver. Both `arguments` and the value must be something that `codec.encode` takes.

    `body` does the work and returns the value. It changes `ws` last, when nothing can fail any more. A `Reject` is
    saved as well, with its workspace. Any other error is not.

    Reusing a call gives `ws` the files it had after that call, and returns the value or raises the `Reject`.
    `reuse` says how long to do so, given the value: "until_again" for a `verify` that found problems, for example.
    Without `reuse` it is always.

    `body` gets a `Start` when the call was cut off after a `save_start`, or was rejected and its item now starts
    again. Otherwise it gets None.

    Inside a check or another saved call, `body` runs and nothing is saved.
    """
    call = current_call().open(name)
    try:
        return await call.make(ws, arguments, body, reuse or (lambda _: "always"))
    except BaseException as error:
        if not is_in_check():
            outcome, told = ended_by(error)
            call.publish("call_stopped", name=name, outcome=outcome, error=told)
        raise


async def save_start(start: Start) -> None:
    """Save where the current call goes on if it is cut off after this. A loop does so after each turn.

    It copies `start.files`, and finishes that even when it is cancelled.
    """
    call = current_call()
    if call.key:
        await call.save("cut off", start.files, attempts=start.attempts)


@contextmanager
def changing(ws: Workspace) -> Iterator[None]:
    """Mark `ws` as being changed in this block. Raise `WorkspaceBusy` when it already is, or when a folder in it or
    around it is."""
    busy = current_call().run.changing
    path = ws.path
    if any(path.is_relative_to(other) or other.is_relative_to(path) for other in busy):
        raise WorkspaceBusy("another call is changing this workspace, or a folder in it or around it; use a fork")
    busy.add(path)
    try:
        yield
    finally:
        busy.remove(path)


@asynccontextmanager
async def kept_folder(group: str, name: str) -> AsyncIterator[Path]:
    """A new folder in the record, such as `harbor/<item>-<name>-1`, for what another program writes in this block.

    So a person can look at it while the program runs, and also when the call is not saved. Nothing deletes it. Keys
    in it are replaced at the end of the block, so a crash can leave them there. Raise `MinicombError` when that is not
    allowed, as for files of root, which Docker leaves when the program was killed.
    """
    call = current_call()
    folder = await in_thread(call.item.new_folder, group, name)
    try:
        yield folder
    finally:
        try:
            await in_thread(call.run.record.secrets.clean_files, folder)
        except OSError as error:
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
    """Add to the chat that is saved with the current call, or for a check, with the `verify` around it."""
    current_call().messages.extend(messages)


def keep_session(chat: object, agent: str, entries: Sequence[Mapping[str, Any]]) -> None:
    """Save all of an agent's chat so far, in the same place as `remember`. It replaces what was kept of `chat`."""
    current_call().sessions[chat] = agent, entries


def emit(kind: EventKind, **data: Any) -> None:
    """Add an event of the current item and step. `EventKind` lists what `data` holds for each kind.

    Keys are replaced in all of it, even one that is split between two `text` events: the end of a text that could be
    the start of a key waits for the next event that is not `usage`.
    """
    current_call().emit(kind, data)


def emit_usage(agent: AgentSettings | LLMSettings, usage: Usage) -> None:
    """Add a `usage` event for what an agent, LLM or solver spent, with an estimate when nobody said what it cost."""
    cost_usd, is_estimate = usage.cost_usd, usage.is_estimate
    if cost_usd is None:
        cost_usd = price_of(usage, agent.model, settings().provider(agent.provider).service)
        is_estimate = cost_usd is not None
    emit(
        "usage",
        agent=agent.name,
        model=agent.model,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_write_tokens=usage.cache_write_tokens,
        cost_usd=cost_usd,
        estimated=is_estimate,
    )


def answered(of: AgentSettings | LLMSettings) -> None:
    """Remember that the model of an agent or LLM is answering, which `Run.answered` is for."""
    current_call().run.answered[of.provider, of.model] = time.monotonic()


def ended_by(error: BaseException) -> tuple[str, str | None]:
    """The outcome and the error for the event about what `error` ended."""
    if isinstance(error, asyncio.CancelledError):
        return "stopped", None
    told = str(error) if isinstance(error, MinicombError) else f"{type(error).__name__}: {error}"
    return "rejected" if isinstance(error, Reject) else "failed", told


async def retrying[T](operation: Callable[[], Awaitable[T]]) -> T:
    """Await `operation()`, and do it again after a `TransientError`, as often as the settings say.

    The waits are events. After the last retry, raise the error. A `retrying` around this one lets that error through,
    and one that was raised because of it, so that retries do not multiply.
    """
    call = current_call()
    call.join()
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
                told = str(error)
            retry += 1
            wait_s = limits.retry_wait_s * 2 ** (retry - 1)
            call.emit("retry_started", {"retry": retry, "retries": limits.retries, "wait_s": wait_s, "error": told})
            await asyncio.sleep(wait_s)
    finally:
        if retry:
            call.emit("retry_ended", {})


@contextmanager
def at_work(of: AgentSettings | LLMSettings | None) -> Iterator[None]:
    """Around what a model does, so that `model_behind` can say which one it was when that fails."""
    try:
        yield
    except MinicombError as error:
        if of and not isinstance(error, Reject):
            vars(error).setdefault(_AT_WORK, of)  # An error of someone's own may have no hash, or be frozen.
        raise


_AT_WORK = "_minicomb_at_work"


def model_behind(error: BaseException) -> AgentSettings | LLMSettings | None:
    """Whose model was at work when `error` was raised, or an error that led to it."""
    left, seen = [error], {id(error)}
    for error in left:
        if _AT_WORK in vars(error):
            return vars(error)[_AT_WORK]
        for other in (error.__cause__, error.__context__):
            if other and id(other) not in seen:
                seen.add(id(other))
                left.append(other)
    return None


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
    """An endpoint whose completions are retried."""

    def __init__(self, endpoint: Endpoint) -> None:
        self.url = endpoint.url
        self.key = endpoint.key
        self._endpoint = endpoint

    async def complete(self, request: CompletionRequest, *, on_text: Callable[[str], None] | None = None) -> Completion:
        return await retrying(lambda: self._endpoint.complete(request, on_text=on_text))
