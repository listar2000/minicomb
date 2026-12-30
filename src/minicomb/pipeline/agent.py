"""Agents, LLMs, and the chats with them."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AsyncExitStack, aclosing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

from jsonschema.validators import validator_for

from minicomb.engine.codec import fingerprint
from minicomb.engine.context import (
    Start,
    agent_settings,
    answered,
    at_end,
    at_work,
    changing,
    check_works,
    emit,
    emit_usage,
    ended_by,
    in_thread,
    is_in_check,
    keep_session,
    llm_settings,
    plugin,
    remember,
    retrying,
    save_start,
    saved_call,
    settings,
    to_the_end,
    variables_for,
)
from minicomb.errors import MinicombError, Reject, TransientError
from minicomb.pipeline.checks import Checks, Report, check, mismatches, require_checks, verify
from minicomb.pipeline.harness import HarnessChat, setup_of
from minicomb.pipeline.sandbox import open_agent_sandbox
from minicomb.protocols import (
    READING,
    WORKSPACE,
    CompletionRequest,
    Message,
    Sandbox,
    TurnEvent,
    Usage,
)
from minicomb.settings import AgentSettings, LLMSettings
from minicomb.workspace import Workspace, new_folder, patterns_of

_KEPT = f"""\
Your working folder is {WORKSPACE}. Everything in it is kept when you stop, so put what does not belong to the result \
in a folder outside it, such as /tmp/scratch: downloads, caches, build output, and files you make only to try \
something. When you have finished, stop."""
"""What a loop adds to its prompt."""

_BROKE_OFF = """\
Your last turn broke off because a service failed, and you do not remember it. The files are as it left them, so look \
at them first, and go on from there. It was the answer to this message:"""

_PROBLEMS = "/problems"
"""Where an agent's sandbox holds the problems that are too long for a message."""

_LONGEST_LIST = 20_000
"""How many characters of problems a message may have. More would fill the chat, which the agent keeps in mind."""

type Reading = Mapping[str, Workspace | Path]
"""Folders an agent may read beside its workspace, by name. It finds each at `/reading/<name>`, and its first message
says so."""


@dataclass(frozen=True)
class Work:
    """How a loop ended when it passed."""

    attempts: int
    """The agent's turns. It is 0 when `check_first` found nothing to do."""
    text: str
    """The agent's last message. It is empty when the files passed before the agent was asked anything."""
    report: Report
    """What the checks in `until` said last, with a rubric's points and reasons."""


class Chat:
    """A conversation you drive yourself. The end of the step or check closes it, and so does `async with`."""

    def __init__(self, partner: _OpenAgent | _OpenLLM) -> None:
        self._partner = partner
        self._turn: asyncio.Task[_Reply] | None = None
        self._closed = False
        at_end(self.close)

    async def say(self, message: str, *, schema: Mapping[str, Any] | None = None) -> Any:
        """Send a message and return the reply's text.

        With `schema`, return the reply as a JSON value that matches it. A reply that does not match goes back with
        its problems, up to three times, and then raises `MinicombError`. An agent finds the schema in its message.

        Raise `MinicombError` for an agent's turn that took longer than `turn_timeout_s`, and for an LLM's reply that
        its output limit cut off. With `schema`, such a reply goes back like one that does not match.
        """
        if schema is None:
            reply = await self._send(message, None)
            if reply.unfinished:
                raise MinicombError(f"{self._partner.name}: {reply.unfinished}")
            return reply.text
        validator_for(schema).check_schema(dict(schema))
        faults: list[str] = []
        for _ in range(4):  # The message, and three corrections.
            reply = await self._send(message, schema)
            value, faults = (None, [reply.unfinished]) if reply.unfinished else _json_in(reply.text, schema)
            if not faults:
                return value
            message = f"Your reply does not fit:\n{_listed(faults)}\n\nReply again, with only the JSON value."
        raise MinicombError(f"{self._partner.name} did not give a reply that matches the schema: {'; '.join(faults)}")

    async def close(self) -> None:
        self._closed = True
        try:
            if self._turn and not self._turn.done():
                # Wait for it: it may be creating a sandbox, or changing the workspace.
                self._turn.cancel()
                await to_the_end(asyncio.wait([self._turn]))
        finally:
            await self._partner.aclose()

    async def _send(self, message: str, schema: Mapping[str, Any] | None) -> _Reply:
        if self._closed:
            raise MinicombError(f"this chat with {self._partner.name} is closed; open one in the step that uses it")
        if self._turn and not self._turn.done():
            raise MinicombError(f"{self._partner.name} is still replying; wait for that, or open another chat")
        self._turn = asyncio.create_task(self._partner.send(message, schema))
        try:
            return await self._turn
        except asyncio.CancelledError:
            caller = asyncio.current_task()
            if self._closed and caller and not caller.cancelling():
                raise MinicombError(f"this chat with {self._partner.name} was closed before the reply came") from None
            raise

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *error: object) -> None:
        await self.close()


@dataclass(frozen=True)
class Agent:
    """A model that works in a sandbox. The settings table `agent.<name>` says which model, harness and sandbox."""

    name: str

    async def work(
        self,
        ws: Workspace,
        prompt: str,
        *,
        until: Checks = (),
        makes: str | Sequence[str] = (),
        reading: Reading | None = None,
        attempts: int | None = None,
        patience: int | None = None,
        check_first: bool = False,
    ) -> Work:
        """Have the agent edit `ws` until the checks pass. This is the loop.

        Each attempt is one turn in the same chat, followed by the checks. The problems they find are the next
        message, or a file that it names if they are very long. `makes` are patterns that must match before any check
        runs, and a missing one is a problem.

        When the last attempt still has problems, `ws` stays as it was and the call raises `Reject`, with the
        problems and the last attempt's files. A turn that takes longer than `turn_timeout_s` is stopped, and the
        checks run on what is there. A turn that a service broke off is retried with the files that it left, and
        when the sandbox has ended, in a new one with a new chat. `patience` ends the loop early after that many
        attempts in a row with the same problems. With `check_first`, the checks run before the first turn, which is
        skipped if they pass and otherwise carries their problems.
        """
        checks = [_made.bind(patterns=patterns_of(makes)), *until] if makes else until
        require_checks(checks)  # Here too, because the first turn costs money and comes before `verify`.
        folders = _workspaces(reading)

        async def loop(start: Start | None) -> Work:
            files = await in_thread((start.files if start else ws).fork)
            used = start.attempts if start else 0
            last = max(used + 1, settings().run.attempts if attempts is None else attempts)
            message = text = ""
            found: list[tuple[str, ...]] = []

            async with aclosing(_OpenAgent(self.name, files, folders, f"{prompt}\n\n{_KEPT}")) as agent:
                report = await verify(files, checks) if start or check_first else None
                while not (report and report.passed):
                    used += 1
                    if not is_in_check():  # There, all of it is a part of the attempt that is checked.
                        emit("attempt_started", attempt=used, attempts=last, agent=self.name)
                    reply = await agent.send(message, found=report)
                    text = reply.text or text
                    # Before the checks, so that a judge that is down costs no turn.
                    await save_start(Start(files, used))

                    report = await verify(files, checks)
                    found.append(report.problems)
                    stuck = patience and found[-patience:] == [report.problems] * patience
                    if not report.passed and (used == last or stuck):
                        reason = f"{self.name} left problems after attempt {used} of {last}: "
                        raise Reject(reason + "".join(report.problems[:1]), problems=report.problems, workspace=files)
                    message = reply.unfinished

            await _replace(ws, files)
            own = report.results[1:] if makes else report.results  # The check of `makes` is not one of the pipeline's.
            return Work(used, text, Report(own))

        with changing(ws):
            arguments = {
                "prompt": prompt,
                "checks": checks,
                "reading": await in_thread(lambda: {name: fingerprint(folders[name]) for name in folders}),
                "attempts": attempts,
                "patience": patience,
                "check_first": check_first,
            }
            return await saved_call(f"{self.name}.work", ws, arguments, loop)

    def chat(self, ws: Workspace, *, reading: Reading | None = None) -> Chat:
        """Open a conversation. The agent gets `ws` as it is at each message, and after each reply `ws` holds its
        edits. So it does after a turn that `turn_timeout_s` stopped, because the agent remembers making them. If you
        cancel `say` yourself, the edits of that turn are lost. A chat ends with its sandbox, so `lifetime_s` has to
        allow for the longest one."""
        return Chat(_OpenAgent(self.name, ws, _workspaces(reading)))


@dataclass(frozen=True)
class LLM:
    """A model called without a sandbox. The settings table `llm.<name>` says which model."""

    name: str

    async def ask(self, message: str, *, schema: Mapping[str, Any] | None = None) -> Any:
        """One message and its reply, as `Chat.say` gives it."""
        return await self.chat().say(message, schema=schema)

    def chat(self) -> Chat:
        return Chat(_OpenLLM(self.name))


@dataclass(frozen=True)
class _Reply:
    text: str
    unfinished: str = ""
    """Why this is not a whole reply, in a sentence that suits the pipeline's author and the model."""


class _OpenAgent:
    """An agent in its sandbox, for one loop or one chat. The sandbox starts with the first message."""

    def __init__(self, name: str, ws: Workspace, reading: Mapping[str, Workspace], opening: str = "") -> None:
        """`opening` begins the first message. With it, a new chat can stand in for one whose sandbox has ended."""
        self.name = name
        self._ws = ws
        self._reading = reading
        self._opening = opening
        self._sandbox: Sandbox | None = None
        self._chat: HarnessChat | None = None
        self._is_new = True
        self._open = AsyncExitStack()

    async def send(
        self, message: str, schema: Mapping[str, Any] | None = None, *, found: Report | None = None
    ) -> _Reply:
        """Take one turn on the workspace as it is now, and leave the agent's edits in it. The message ends with
        what checks `found`.

        When a service breaks the turn off, the next try goes on with the files that it left. When the sandbox has
        ended, it starts another one, unless that would lose what was said in the chat."""
        mine = agent_settings(self.name)
        files, broke_off = self._ws, False

        async def turn() -> tuple[_Reply, Workspace]:
            nonlocal files, broke_off
            sandbox = self._sandbox or await self._start_sandbox(mine)
            has_ended = False
            try:
                await sandbox.upload(files.path, WORKSPACE)
                told = await self._whole(message, schema, found, sandbox)
            except TransientError as error:
                failure, has_ended = error, True  # Copying was retried already.
            else:
                try:
                    return await self._try(f"{_BROKE_OFF}\n\n{told}" if broke_off else told, sandbox, mine, shown)
                except TransientError as error:
                    failure = error
                try:
                    left = await _download(sandbox)
                except TransientError:
                    has_ended = True
                except MinicombError:
                    pass  # There is nothing to go on from, so the next try starts from the same files.
                else:
                    if await in_thread(lambda: left.hashes() != files.hashes()):
                        files, broke_off = left, True
            if has_ended and (self._opening or self._is_new):
                await self._open.aclose()
                self._sandbox, self._chat, self._is_new = None, None, True
                # A new error, because `retrying` does not try again after one that it has given up on.
                raise TransientError(str(failure))
            raise failure

        with changing(self._ws):
            with _shown(mine) as shown:
                reply, left = await retrying(turn)
                shown.unfinished = reply.unfinished
            self._is_new = False
            await _replace(self._ws, left)
        return reply

    async def _whole(
        self, message: str, schema: Mapping[str, Any] | None, found: Report | None, sandbox: Sandbox
    ) -> str:
        """The message, with all that the agent has to know beside it."""
        parts = [self._opening, message] if self._is_new else [message]
        if self._is_new and self._reading:
            folders = _listed([f"{READING}/{name}" for name in self._reading])
            parts.append(f"You can also read these folders:\n{folders}")
        if schema is not None:
            wanted = json.dumps(schema, ensure_ascii=False)
            parts.append(f"Reply with only a JSON value that matches this JSON Schema:\n{wanted}")
        if found:
            parts.append(await _told(found, sandbox))
        return "\n\n".join(filter(None, parts))

    async def _try(
        self, message: str, sandbox: Sandbox, mine: AgentSettings, shown: _Shown
    ) -> tuple[_Reply, Workspace]:
        """The agent's reply, and the files as it leaves them."""
        if self._chat is None:
            provider = settings().provider(mine.provider)
            harness, endpoint = plugin("harness", mine.harness), plugin("provider", mine.provider)
            self._chat = HarnessChat(harness, sandbox, mine, provider, endpoint)
        limit = asyncio.timeout(mine.turn_timeout_s)
        try:
            with shown.counting():
                async with limit:
                    text = await self._chat.turn(message, on_event=shown.add)
            reply = _Reply(text)
        except TimeoutError:
            if not limit.expired():
                raise
            reply = _Reply("", f"The turn took longer than {mine.turn_timeout_s:g} seconds, so it was stopped.")
        remember(*_exchange(message, reply.text))
        if session := await retrying(self._chat.session):
            keep_session(self._chat, self.name, session)
        return reply, await _download(sandbox)

    async def _start_sandbox(self, mine: AgentSettings) -> Sandbox:
        url = plugin("provider", mine.provider).url
        check_works(mine, url)
        setup = setup_of(plugin("harness", mine.harness))
        opening = open_agent_sandbox(mine.sandbox, setup=setup, url=url, env=variables_for(mine))
        sandbox = await self._open.enter_async_context(opening)
        for folder, files in self._reading.items():
            await sandbox.upload(files.path, f"{READING}/{folder}")
        self._sandbox = sandbox
        return sandbox

    async def aclose(self) -> None:
        await self._open.aclose()


class _OpenLLM:
    """An LLM in a chat, with the messages so far."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._messages: tuple[Message, ...] = ()

    async def send(self, message: str, schema: Mapping[str, Any] | None = None) -> _Reply:
        mine = llm_settings(self.name)
        messages = (*self._messages, Message("user", message))
        with _shown(mine) as shown, shown.counting():
            # Not through `retrying`: this endpoint retries by itself.
            ended = await plugin("provider", mine.provider).complete(
                CompletionRequest(mine.model, messages, schema=schema, options=mine.options),
                on_text=lambda text: shown.add(TurnEvent("text", text)),
            )
            shown.add(TurnEvent("usage", usage=ended.usage))
            shown.unfinished = "The reply reached the output limit, so it was cut off." if ended.cut else ""
        exchange = _exchange(message, ended.text)
        remember(*exchange)
        self._messages += exchange
        return _Reply(ended.text, shown.unfinished)

    async def aclose(self) -> None:
        """Nothing is open."""


@dataclass
class _Shown:
    """What the record is told about a turn."""

    of: AgentSettings | LLMSettings
    unfinished: str = ""
    """What `_Reply.unfinished` says."""
    _began: bool = False
    _counted: bool = False

    def add(self, event: TurnEvent) -> None:
        self._began = True
        if event.kind == "usage":
            self._counted = True
            emit_usage(self.of, event.usage)
        elif event.kind in ("text", "tool"):
            answered(self.of)
            emit(event.kind, text=event.text)

    @contextmanager
    def counting(self) -> Iterator[None]:
        """Around one try of the turn. When it ends without saying what it spent, or breaks off after it began, it may
        have spent more than it reported, so the run's cost must not look exact."""
        self._began = self._counted = ended = False
        try:
            yield
            ended = True
            answered(self.of)  # A harness may tell nothing before the reply.
        finally:
            if not self._counted if ended else self._began:
                emit_usage(self.of, Usage())


@contextmanager
def _shown(of: AgentSettings | LLMSettings) -> Iterator[_Shown]:
    """Emit the events of one turn of an agent or an LLM, with all its tries: its start, what it writes and does, what
    it spent, and how it ended."""
    emit("turn_started", agent=of.name, model=of.model)
    shown = _Shown(of)
    outcome, told = "done", None
    try:
        with at_work(of):
            yield shown
        if shown.unfinished:
            outcome, told = "failed", shown.unfinished
    except BaseException as error:
        outcome, told = ended_by(error)
        raise
    finally:
        emit("turn_ended", agent=of.name, outcome=outcome, error=told)


@check
def _made(ws: Workspace, patterns: Sequence[str] = ()):
    for pattern in patterns:
        if not ws.exists(pattern):
            yield f"no file matches {pattern}"


def _workspaces(reading: Reading | None) -> dict[str, Workspace]:
    folders = (reading or {}).items()
    return {name: folder if isinstance(folder, Workspace) else Workspace(folder) for name, folder in folders}


async def _download(sandbox: Sandbox) -> Workspace:
    # Into a new folder, where no link that the agent left earlier can lead the download astray.
    files = Workspace(new_folder())
    await sandbox.download(WORKSPACE, files.path)
    return files


async def _replace(ws: Workspace, files: Workspace) -> None:
    """Make `ws` equal `files`, and delete `files`."""

    def move() -> None:
        ws.adopt(files)
        shutil.rmtree(files.path, ignore_errors=True)  # What cannot be deleted goes when the call ends.

    await in_thread(move)


def _exchange(message: str, reply: str) -> tuple[Message, ...]:
    """A turn's messages. Some services refuse a message that is empty or blank, so such a reply is left out."""
    question = Message("user", message)
    return (question, Message("assistant", reply)) if reply.strip() else (question,)


async def _told(found: Report, sandbox: Sandbox) -> str:
    """What an agent is told after the checks."""
    notes = [result.note for result in found.results if result.note]
    told = "\n\n".join([f"The files have these problems:\n{_listed(found.problems)}", *notes])
    if len(told) > _LONGEST_LIST:
        folder = Workspace(new_folder())
        folder.write("problems.md", told.encode(errors="replace"))  # A file's name can have bytes that are no text.
        await sandbox.upload(folder.path, _PROBLEMS)
        told = f"The files have problems. Their list is too long for a message, so read it in {_PROBLEMS}/problems.md."
    return f"{told}\n\nGo on with the same files. When every problem is solved, stop."


def _listed(lines: Sequence[str]) -> str:
    return "\n".join(f"- {line}" for line in lines)


def _json_in(reply: str, schema: Mapping[str, Any]) -> tuple[Any, list[str]]:
    """The JSON value in a reply, which may be in a code block, and why it does not match."""
    blocks = re.findall(r"^```\w*\n(.*?)^```", reply, re.DOTALL | re.MULTILINE)
    try:
        value = json.loads(blocks[-1] if blocks else reply, parse_constant=_refuse)
    except ValueError as error:
        return None, [f"it is not JSON: {error}"]
    return value, [*mismatches(value, schema)]


def _refuse(constant: str) -> None:
    """Python would read `NaN` and `Infinity`, and `NaN` is within every `maximum`."""
    raise ValueError(f"{constant} is not a JSON value")
