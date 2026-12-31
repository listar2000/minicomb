"""Agents, LLMs, and the sessions with them."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Self
from uuid import uuid4

from jsonschema.validators import validator_for

from minicomb.engine.files.line import OpenView, claiming, commits, digest, missing, open_view, version_at
from minicomb.engine.files.trees import Committed, Names
from minicomb.engine.record.kept import SavedReply
from minicomb.engine.run.call import may_pass
from minicomb.engine.run.context import (
    agent_settings,
    at_end,
    check_works,
    emit,
    emit_commit,
    emit_usage,
    ended_by,
    found_reply,
    is_in_check,
    keep_session,
    llm_settings,
    may_go_on,
    name_of_session,
    plugin,
    remember,
    retrying,
    save_reply,
    saved_call,
    secrets,
    settings,
    variables_for,
)
from minicomb.errors import FileProblem, MinicombError, Reject, TransientError
from minicomb.patterns import Patterns, checked, leads_to, names_in, within
from minicomb.pipeline.checks import Checks, Report, mismatches, require_checks, run_checks, seen_by, written_by
from minicomb.pipeline.harness import HarnessSession, ProgramKilled, TimeIsUp
from minicomb.pipeline.sandbox import version_of
from minicomb.protocols import READING, WORKSPACE, CompletionRequest, Message, ReplyEvent, Usage
from minicomb.settings import AgentSettings, LLMSettings
from minicomb.waiting import to_the_end
from minicomb.workspace import Version, Workspace, awaited, strict_json

_BROKE_OFF = """\
Your last reply broke off because {why}. Programs that you had started have ended. What you did last may be missing, \
in the files or in what you remember, so look at the files first, and go on from there. This is the message that you \
were working on:"""

_FAILED = "a service failed"
_KILLED = """\
the program that you run in was killed. One of your commands did it, or they took all the memory. Stop only programs \
that you started, by their number"""

_NEW_MACHINE = """\
Your machine was lost or stopped, and this is a new one. It has what was saved last, which may be a few minutes old, \
and the files and what you remember may not fit together. Programs that you had started have ended. So look at the \
files first, and go on from there. Only this message counts now, also if you remember a later one:"""

_PROBLEMS = f"{READING}/problems.md"
"""Where an agent finds the problems that are too long for a message."""

_LONGEST_LIST = 20_000
"""How many characters of problems a message may have. More would fill the session, which the agent keeps in mind."""

_MOST_FAULTS = 50
"""How many mismatches of a reply go back."""

_MOST_NAMES = 6
"""How many files or folders a message names of those that were put back, and of those that are not kept."""

type Reading = Mapping[str, Workspace | Version | Path]
"""Folders an agent may read beside its workspace, by name. It finds each at `/reading/<name>`, and its first message
says so. Each has to hold a file when the agent starts."""


@dataclass(frozen=True)
class Work:
    """How a loop ended when it passed."""

    attempts: int
    """How many it took. It is 0 when `check_first` found nothing to do."""
    text: str
    """The agent's last message. It is empty when the files passed before the agent was asked anything."""
    report: Report
    """What the checks in `until` said last, with a rubric's points and reasons."""


class Session:
    """A session that you drive yourself. The end of the step or check closes it, and so does `async with`."""

    def __init__(self, partner: _OpenAgent | _OpenLLM) -> None:
        self._partner = partner
        self._reply: asyncio.Task[_Reply] | None = None
        self._closed = False
        at_end(lambda: self._end(may_go_on()))

    @awaited
    async def say(self, message: str, *, schema: Mapping[str, Any] | None = None) -> Any:
        """Send a message and return the reply's text.

        With `schema`, return the reply as a JSON value that matches it. A reply that does not match goes back with
        its problems, up to three times, and then raises `MinicombError`. The schema may be of anything, such as a list
        or a number.

        Raise `MinicombError` for an agent's reply that took longer than `reply_timeout_s`, and for an LLM's reply that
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
            value, faults = (None, [reply.unfinished]) if reply.unfinished else _json_in(reply, schema)
            if not faults:
                return value
            message = f"Your reply does not fit:\n{_listed(faults)}\n\nReply again, with only the JSON value."
        raise MinicombError(f"{self._partner.name} did not give a reply that matches the schema: {'; '.join(faults)}")

    async def close(self) -> None:
        """End the session before its step does. A reply that has not come yet is given up."""
        await self._end(may_go_on=False)

    async def _end(self, may_go_on: bool) -> None:
        self._closed = True
        try:
            if self._reply and not self._reply.done():
                # Wait for it: it may be opening its view, or changing the workspace.
                self._reply.cancel()
                await to_the_end(asyncio.wait([self._reply]))
        finally:
            await self._partner.end(may_go_on)

    async def _send(self, message: str, schema: Mapping[str, Any] | None) -> _Reply:
        if self._closed:
            raise MinicombError(f"this session with {self._partner.name} is closed; open one in the step that uses it")
        if self._reply and not self._reply.done():
            raise MinicombError(f"{self._partner.name} is still replying; wait for that, or open another session")
        self._reply = asyncio.create_task(self._partner.send(message, schema))
        try:
            return await self._reply
        except asyncio.CancelledError:
            caller = asyncio.current_task()
            if self._closed and caller and not caller.cancelling():
                raise MinicombError(
                    f"this session with {self._partner.name} was closed before the reply came"
                ) from None
            raise

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, _: object, error: BaseException | None, *trace: object) -> None:
        await self._end(may_pass(error))


@dataclass(frozen=True)
class Agent:
    """A model that works in a sandbox. The settings table `agent.<name>` says which model and harness."""

    name: str

    @awaited
    async def work(
        self,
        ws: Workspace,
        prompt: str,
        *,
        sees: str | Sequence[str] | None = None,
        writes: str | Sequence[str] | None = None,
        until: Checks = (),
        reading: Reading | None = None,
        attempts: int | None = None,
        patience: int | None = None,
        check_first: bool = False,
    ) -> Work:
        """Have the agent work on the files of `ws` until the checks pass. This is the loop.

        Each attempt is one reply in the same session, followed by the checks. The problems they find are the next
        message, or a file that it names if they are very long.

        `sees` are patterns for the only files that the agent finds, besides those that it may write and the evidence of
        the checks. `writes` are patterns for what is kept of its work, and each plain name in them has to exist after a
        reply, or that is a problem. A pattern with `*` may match nothing, so write `notes/**` for a folder that may
        stay empty. Another file that it changes is put back, and one that it adds is not kept. It is told so, and also
        what is kept, so the prompt only has to say what to make. Without `sees`, it finds everything, and without
        `writes`, everything is kept. With `sees`, it needs `writes` too, and each plain name in `sees` has to exist
        when it starts.

        `until` is a list of checks and rubrics. They run in order after each reply, and those in a tuple at the same
        time. The first with a problem ends the list, so put the cheap ones first. `reading` are folders to read beside
        the workspace, by name: a `Path` on this computer, a version or a workspace. Each has to hold
        a file. The agent finds it at `/reading/<name>`, and is told so.

        When the last attempt still has problems, `ws` stays as it was and the call raises `Reject`, with the problems,
        and the last attempt's files as its `version`. A reply that takes longer than `reply_timeout_s` is stopped, and
        the checks run on what is there. When a service breaks a reply off, the message is sent again, with the files as
        they are then. Without `attempts`, there are as many as `run.attempts` in the settings says, which is 3 if
        nobody sets it. `patience` ends the loop early after that many attempts in a row with the same problems. In a
        run that goes on with a loop, the last attempt before counts, and none before that. With `check_first`, the
        checks run before the first reply, which is skipped if they pass and otherwise carries their problems.

        ```python
        work = await writer.work(
            ws,
            "Write page.md from outline.json.",
            sees="outline.json",
            writes="page.md",
            until=[has_title, (links_work, spelling), quality],
            reading={"corpus": Path("corpus")},
        )
        ```
        """
        for name, number in {"attempts": attempts, "patience": patience}.items():
            if number is not None and number < 1:
                raise ValueError(f"`{name}` has to be at least 1, and it is {number}")
        # Nothing may be awaited before `saved_call`, so that calls of one `gather` start from the same files.
        require_checks(until)  # Here too, because the first reply costs money and comes before the checks.
        seen, written = _limits(sees, writes)
        folders = _versions(reading)
        evidence = written_by(until)

        async def loop(mine: Workspace, start: SavedReply | None) -> Work:
            used = start.attempts if start else 0
            last = max(used, settings().run.attempts if attempts is None else attempts)
            message, text = prompt, start.text if start else ""
            found: list[tuple[str, ...]] = []

            note = f"{_kept(seen, written)} When you have finished, stop."
            begun = prompt, version_at(mine, commits(mine)[0], mine.folder)
            told: Any = {"reading": folders, "note": note, "replies": used, "begun": begun}
            agent = _OpenAgent(self.name, mine, seen, written, evidence=evidence, **told)
            async with agent:
                report = await run_checks(mine, until, writes=written) if start or check_first else None
                while not (report and report.passed):
                    if report and used:  # Also when an earlier run made the attempt.
                        found.append(report.problems)
                        stuck = patience and found[-patience:] == [report.problems] * patience
                        if used >= last or stuck:
                            reason = f"{self.name} left problems after attempt {used} of {last}: "
                            reason += "".join(report.problems[:1])
                            raise Reject(reason, problems=report.problems, version=mine.version)
                    used += 1
                    if not is_in_check():  # There, all of it is a part of the attempt that is checked.
                        emit("attempt_started", attempt=used, attempts=last, agent=self.name)
                    reply = await agent.send(message, found=report)
                    text = reply.text or text
                    # Before the checks, so that a judge that is down costs no reply.
                    await save_reply(mine, used, text)
                    report = await run_checks(mine, until, writes=written)
                    message = reply.unfinished

            # The result about `writes` is not one of the pipeline's checks.
            return Work(used, text, Report(report.results[bool(names_in(written)) :]))

        arguments = {
            "prompt": prompt,
            "sees": seen,
            "writes": written,
            "checks": until,
            "reading": folders,
            "attempts": attempts,
            "patience": patience,
            "check_first": check_first,
        }
        sees_all, writes_all = [seen, written, *seen_by(until)], [written, *evidence]
        return await saved_call(f"{self.name}.work", ws, arguments, loop, sees=sees_all, writes=writes_all)

    def session(
        self,
        ws: Workspace,
        *,
        sees: str | Sequence[str] | None = None,
        writes: str | Sequence[str] | None = None,
        reading: Reading | None = None,
    ) -> Session:
        """Open a session. The agent finds `ws` as it is at each message, and after each reply `ws` holds its
        edits, also after one that `reply_timeout_s` stopped. If you cancel `say` yourself, or if the
        reply fails for another reason, its edits are lost. Those of a reply that does not fit `schema` are kept.

        `sees`, `writes` and `reading` are those of `work`, but a name in `writes` need not exist after a reply. With
        `writes=()`, nothing is kept.

        When a step with a session in it was interrupted, it runs again from its top. docs/run/record.md says when the
        agent can go on in its session then. Your code has to send the same messages, so put no time and no random
        number in them.

        ```python
        async with writer.session(ws, writes="plan.md") as session:
            await session.say("Write a plan in plan.md.")
            risks = await session.say("Which risks does it have?")
        ```
        """
        seen, written = _limits(sees, writes)
        note = "" if written is None else _kept(seen, written)
        return Session(_OpenAgent(self.name, ws, seen, written, reading=_versions(reading), note=note))


@dataclass(frozen=True)
class LLM:
    """A model called without a sandbox. The settings table `llm.<name>` says which model."""

    name: str

    @awaited
    async def ask(self, message: str, *, schema: Mapping[str, Any] | None = None) -> Any:
        """One message and its reply, as `session.say` gives it. Each call is a new session.

        ```python
        answer = await LLM("editor").ask("Name three birds.", schema={"type": "array", "items": {"type": "string"}})
        ```
        """
        return await self.session().say(message, schema=schema)

    def session(self) -> Session:
        """Open a session, in which the LLM remembers what was said. It sees no files, so put what it needs in the
        message."""
        return Session(_OpenLLM(self.name))


@dataclass(frozen=True)
class _Reply:
    text: str
    unfinished: str = ""
    """Why this is not a whole reply, in a sentence that suits the pipeline's author and the model."""
    wrapped: bool = False
    """Whether the model was asked for `_in_an_object(schema)`."""


class _OpenAgent:
    """An agent in a view of a workspace, for one loop or one session. The view opens with the first message."""

    def __init__(
        self,
        name: str,
        ws: Workspace,
        sees: Patterns,
        writes: Patterns,
        *,
        reading: Mapping[str, Version],
        evidence: Sequence[Patterns] = (),
        note: str = "",
        replies: int = 0,
        begun: tuple[str, Version] | None = None,
    ) -> None:
        """`note` goes with the first message. A loop says how many `replies` an earlier run made and saved, and with
        which message and files it began. For a session, those are the first ones that it gets."""
        self.name = name
        self._ws = ws
        self._sees = sees
        self._writes = writes
        self._evidence = evidence
        self._reading = reading
        self._note = note
        self._replies = replies
        self._begun = begun
        self._name = ""
        """What `name_of_session` gave before anything was awaited, so that equal sessions keep their order."""
        self._view: OpenView | None = None
        self._session: HarnessSession | None = None
        self._is_new = True
        self._news = ""
        """What the agent should know about its last reply, besides what the checks found."""
        self._not_kept = Names()
        """The files beside those that are kept, after its last reply."""

    async def send(
        self, message: str, schema: Mapping[str, Any] | None = None, *, found: Report | None = None
    ) -> _Reply:
        """Get one reply on the workspace as it is now, and leave there what is kept of it. The message ends with what
        checks `found`.

        When something breaks the reply off, the next try goes on with the files that it left. When the item starts
        again and a save has this reply, it is not made again."""
        mine = agent_settings(self.name)
        broken: list[Committed] = []
        # The words of a loop are others when it goes on, but what the checks found is the same.
        about = [found and found.as_json()] if self._begun else [message, schema]
        asked = hashlib.sha256(json.dumps(about, sort_keys=True).encode()).hexdigest()
        if not self._name:
            first = ["loop", self._begun[0]] if self._begun else ["session", message]
            limits = [self._ws.folder, self._sees, self._writes, self._evidence]
            self._name = name_of_session(mine, [first, limits])
        why = ""

        async def answer() -> _Reply:
            nonlocal why
            told = await self._whole(message, schema, found, view)  # If this fails, the agent has not begun.
            if why:
                in_vain = _in_vain(_after(broken), self._writes, self._not_kept) if broken else ""
                told = "\n\n".join(filter(None, [_BROKE_OFF.format(why=why), told, in_vain]))
            if is_moved:
                told = f"{_NEW_MACHINE}\n\n{told}"
            try:
                return await self._try(told, view, mine, shown)
            except TransientError as error:
                if isinstance(error, ProgramKilled):
                    why = _KILLED  # It hears that until it has answered, or it would do the same again.
                why = why or _FAILED
                broken.append(await view.pause())
                raise

        said = "" if self._is_new or found else message
        with claiming(self._ws, self._writes), _shown(mine, said) as shown:
            view = self._view or await self._open(mine)
            earlier = await view.begin(self._replies, asked, any_half=self._begun is not None)
            self._replies += 1
            if earlier:
                found_reply()
                told, landed = earlier
                reply = _Reply(told.text or "", told.unfinished)
                emit_commit(landed)
                shown.add(ReplyEvent("text", reply.text))
                shown.unfinished = reply.unfinished
                await self._remember(message, reply, view, mine)
                self._is_new = False
                return reply
            is_moved, view.is_found = view.is_found, False
            reply = await retrying(answer)
            shown.unfinished = reply.unfinished
            kept = await view.keep(reply.text, reply.unfinished)
            emit_commit(_after([*broken, kept]))
        if self._writes != ():  # Otherwise it knows already that nothing is kept.
            self._news = _in_vain(kept, self._writes, self._not_kept)
            self._not_kept = kept.left_out
        self._is_new = False
        return reply

    async def _open(self, mine: AgentSettings) -> OpenView:
        """The agent's view, which may have come with a save."""
        await check_works(mine, plugin("provider", mine.provider).url)
        await self._ws.files(*(self._sees or ()))  # In a check, this raises for what the check does not see.
        if absent := await missing(self._ws, self._sees):
            raise FileProblem(f"{self.name} cannot start without {', '.join(absent)}")
        for name, files in self._reading.items():
            if not await files.exists("**"):
                raise FileProblem(f"{self.name} cannot start, because there is no file in what it reads as {name}")
        files = self._begun[1] if self._begun else self._ws
        contents = [await digest(files, some) for some in (self._sees, self._writes)]
        read = {name: await digest(version) for name, version in self._reading.items()}
        # Only the keys of now are replaced in what comes from a view, so none is found again from a run with others. An
        # agent can know any of them, such as from the report of a check.
        keys = [sorted(secrets().forms), sorted(variables_for(mine).items())]
        name = hashlib.sha256(json.dumps([self._name, contents, read, keys]).encode()).hexdigest()[:32]
        self._view = await open_view(
            self._ws,
            sees=self._sees,
            writes=self._writes,
            evidence=self._evidence,
            reading=self._reading,
            env=variables_for(mine),
            privileged=mine.privileged,
            name=name,
        )
        return self._view

    async def _whole(self, message: str, schema: Mapping[str, Any] | None, found: Report | None, view: OpenView) -> str:
        """The message, with all that the agent has to know beside it."""
        parts = [message, self._note] if self._is_new else [message]
        if self._is_new and self._reading:
            folders = _listed([f"{READING}/{name}" for name in self._reading])
            parts.append(f"You can also read these folders:\n{folders}")
        parts.append(self._news)
        if schema is not None:
            wanted = json.dumps(schema, ensure_ascii=False)
            parts.append(f"Reply with only a JSON value that matches this JSON Schema:\n{wanted}")
        if found:
            parts.append(await _told(found, view))
        return _text("\n\n".join(filter(None, parts)))

    async def _try(self, message: str, view: OpenView, mine: AgentSettings, shown: _Shown) -> _Reply:
        session = self._harness_session(view, mine)
        try:
            with shown.counting():
                reply = _Reply(await session.reply(message, limit_s=mine.reply_timeout_s, on_event=shown.add))
        except TimeIsUp:
            reply = _Reply("", f"The reply took longer than {mine.reply_timeout_s:g} seconds, so it was stopped.")
        await self._remember(message, reply, view, mine)
        return reply

    async def _remember(self, message: str, reply: _Reply, view: OpenView, mine: AgentSettings) -> None:
        """Put a reply and the whole session in the record of the current call."""
        session = self._harness_session(view, mine)
        remember(*_exchange(message, reply.text))
        if entries := await retrying(session.entries):
            keep_session(session, self.name, entries)

    def _harness_session(self, view: OpenView, mine: AgentSettings) -> HarnessSession:
        if self._session is None:
            provider = settings().provider(mine.provider)
            harness, endpoint = plugin("harness", mine.harness), plugin("provider", mine.provider)
            self._session = HarnessSession(harness, view, mine, provider, endpoint, secrets())
        return self._session

    async def end(self, may_go_on: bool) -> None:
        """End the session. With `may_go_on`, a later start of the item can go on in it."""
        if self._view:
            await (self._view.leave() if may_go_on else self._view.close())

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, _: object, error: BaseException | None, *trace: object) -> None:
        await self.end(may_pass(error))


class _OpenLLM:
    """An LLM in a session, with the messages so far."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._id = uuid4().hex
        self._company = ""
        """Who gave the first answer. Only this company has the session in its cache."""
        self._messages: tuple[Message, ...] = ()

    async def send(self, message: str, schema: Mapping[str, Any] | None = None) -> _Reply:
        mine = llm_settings(self.name)
        message = _text(message)
        messages = (*self._messages, Message("user", message))
        wrapped = schema is not None and schema.get("type") != "object"
        asked = _in_an_object(schema) if schema is not None and wrapped else schema
        with _shown(mine, message if self._messages else "") as shown, shown.counting():
            # Not through `retrying`: this endpoint retries by itself.
            ended = await plugin("provider", mine.provider).complete(
                CompletionRequest(
                    mine.model,
                    messages,
                    schema=asked,
                    options=mine.options,
                    session=self._id,
                    company=mine.company or self._company,
                ),
                on_text=lambda text: shown.add(ReplyEvent("text", text)),
            )
            self._company = self._company or ended.company
            shown.add(ReplyEvent("usage", usage=ended.usage))
            shown.unfinished = "The reply reached the output limit, so it was cut off." if ended.cut else ""
        exchange = _exchange(message, ended.text)
        remember(*exchange)
        self._messages += exchange
        return _Reply(ended.text, shown.unfinished, wrapped)

    async def end(self, may_go_on: bool) -> None:
        """Nothing is open."""


@dataclass
class _Shown:
    """What the record is told about a reply."""

    of: AgentSettings | LLMSettings
    unfinished: str = ""
    """What `_Reply.unfinished` says."""
    _began: bool = False
    _counted: bool = False

    def add(self, event: ReplyEvent) -> None:
        self._began = True
        if event.kind == "usage":
            self._counted = True
            emit_usage(self.of, event.usage)
        elif event.kind in ("text", "tool"):
            emit(event.kind, text=event.text)

    @contextmanager
    def counting(self) -> Iterator[None]:
        """Around one try of the reply. When it ends without saying what it spent, or breaks off after it began, it may
        have spent more than it reported, so the run's cost must not look exact."""
        self._began = self._counted = ended = False
        try:
            yield
            ended = True
        finally:
            if not self._counted if ended else self._began:
                emit_usage(self.of, Usage())


@contextmanager
def _shown(of: AgentSettings | LLMSettings, message: str) -> Iterator[_Shown]:
    """Emit the events of one reply of an agent or an LLM, with all its tries: its start, what it writes and does, what
    it spent, and how it ended. `message` is what a session is told after its first reply."""
    emit("reply_started", agent=of.name, model=of.model, message=message)
    shown = _Shown(of)
    outcome, told = "done", None
    try:
        yield shown
        if shown.unfinished:
            outcome, told = "failed", shown.unfinished
    except BaseException as error:
        outcome, told = ended_by(error)
        raise
    finally:
        emit("reply_ended", agent=of.name, outcome=outcome, error=told)


def _limits(sees: str | Sequence[str] | None, writes: str | Sequence[str] | None) -> tuple[Patterns, Patterns]:
    if sees is not None and writes is None:
        raise ValueError("an agent with `sees` needs `writes` too; with `writes=()`, nothing is kept of what it does")
    return checked(sees), checked(writes)


def _versions(reading: Reading | None) -> dict[str, Version]:
    for name in reading or {}:
        if name in ("", ".", "..") or "/" in name:
            raise ValueError(f"{name!r} in `reading` has to be the name of one folder, because it is in {READING}")
    return {name: version_of(folder) for name, folder in (reading or {}).items()}


def _kept(sees: Patterns, writes: Patterns) -> str:
    """What an agent has to know about its folder before it begins."""
    outside = "a folder outside it, such as /tmp/scratch"
    if writes is None:
        kept = (
            f"Everything in it is kept when you stop, so put what does not belong to the result in {outside}: "
            "downloads, caches, build output, and files you make only to try something."
        )
    elif writes == ():
        kept = "You can change and run what you like there, but nothing of it is kept."
    else:
        mine = ", ".join(pattern for pattern in writes if not pattern.startswith("!")) or "everything in it"
        # A name that it does not see is not for it to know.
        others = [pattern[1:] for pattern in writes if pattern.startswith("!") and not within((pattern[1:],), sees)]
        but = f", but not to {', '.join(others)}" if others else ""
        kept = (
            f"You may write to {mine}{but}. What you write there is kept when you stop. Everything else in the folder "
            "is only for you to read: if you change a file, it is put back, and if you add one, it is lost. To try "
            f"something, use {outside}."
        )
    return f"Your working folder is {WORKSPACE}. {kept}"


def _in_vain(reply: Committed, writes: Patterns, known: Names) -> str:
    """What an agent did in its folder that was not kept, without what is `known` to it."""
    told = []
    if reply.put_back.count:
        named = _named(reply.put_back, writes)
        told.append(f"You changed or removed files that you may not write, so they are again as they were: {named}.")
    if reply.left_out.count > known.count or not set(known.first).issuperset(reply.left_out.first):
        named = _named(reply.left_out, writes)
        told.append(f"These files that you made are not kept, which is fine unless the result needs them: {named}.")
    return "\n\n".join(told)


def _after(tries: Sequence[Committed]) -> Committed:
    """The last try of a reply, with what was put back and what was not kept in all of them. A name may be in several,
    so the counts are the least that they can be."""

    def all_of(names: Iterable[Names]) -> Names:
        first = sorted({name for some in names for name in some.first})
        return Names(max([len(first), *(some.count for some in names)]), tuple(first[:100]))

    return replace(
        tries[-1],
        put_back=all_of([done.put_back for done in tries]),
        left_out=all_of([done.left_out for done in tries]),
    )


def _named(names: Names, writes: Patterns) -> str:
    """The names for a message. A folder stands for several files in it if the agent may write nothing there."""

    def folder_of(name: str) -> str:
        parts = name.split("/")
        ways = ("/".join(parts[:depth]) for depth in range(1, len(parts)))
        return next((f"{way}/" for way in ways if not leads_to(writes, way)), name)

    groups = defaultdict[str, list[str]](list)
    for name in names.first:
        groups[folder_of(name)].append(name)
    largest = sorted(groups.items(), key=lambda group: -len(group[1]))
    short = [folder if len(files) > 1 else files[0] for folder, files in largest]
    if len(short) <= _MOST_NAMES and names.count <= len(names.first):
        return ", ".join(short)
    return f"{', '.join(short[:_MOST_NAMES])} and more, {names.count:,} files in all"


def _text(message: str) -> str:
    """The message with `?` for what is no text and cannot be sent, such as some bytes in the name of a file."""
    return message.encode(errors="replace").decode()


def _exchange(message: str, reply: str) -> tuple[Message, ...]:
    """A reply's messages. Some services refuse a message that is empty or blank, so such a reply is left out."""
    question = Message("user", message)
    return (question, Message("assistant", reply)) if reply.strip() else (question,)


async def _told(found: Report, view: OpenView) -> str:
    """What an agent is told after the checks."""
    notes = [result.note for result in found.results if result.note]
    told = "\n\n".join([f"The files have these problems:\n{_listed(found.problems)}", *notes])
    if len(told) > _LONGEST_LIST:
        written = await view.exec(f"mkdir -p {READING} && cat > {_PROBLEMS}", stdin=_text(told))
        if written.exit_code:
            raise MinicombError(f"the problems could not be written into the sandbox: {written.stderr.strip()}")
        told = f"The files have problems. Their list is too long for a message, so read it in {_PROBLEMS}."
    return f"{told}\n\nGo on with the same files. When every problem is solved, stop."


def _listed(lines: Sequence[str]) -> str:
    return "\n".join(f"- {line}" for line in lines)


def _in_an_object(schema: Mapping[str, Any]) -> dict[str, Any]:
    """The schema of an object whose field `value` matches this schema. Some GPT models refuse any other, or reply with
    an object that nobody asked for."""
    inner = dict(schema)
    of_all = {name: inner.pop(name) for name in ("$schema", "$defs", "definitions") if name in inner}
    fields = {"properties": {"value": inner}, "required": ["value"], "additionalProperties": False}
    return {**of_all, "type": "object", **fields}


def _json_in(reply: _Reply, schema: Mapping[str, Any]) -> tuple[Any, list[str]]:
    """The JSON value in a reply, which may be in a code block, and why it does not match."""
    blocks = re.findall(r"^```\w*\n(.*?)^```", reply.text, re.DOTALL | re.MULTILINE)
    try:
        value = strict_json(blocks[-1] if blocks else reply.text)
    except ValueError as error:
        return None, [f"it is not JSON: {error}"]
    if reply.wrapped and isinstance(value, dict) and [*value] == ["value"]:  # Some models never see the schema.
        value = value["value"]
    faults = [*mismatches(value, schema)]
    more = [f"and {len(faults) - _MOST_FAULTS:,} more"] if len(faults) > _MOST_FAULTS else []
    return value, faults[:_MOST_FAULTS] + more
