"""Runs an agent's replies in its view, in the same way for every harness."""

from __future__ import annotations

import asyncio
import json
import shlex
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import suppress
from typing import Any
from uuid import uuid4

from minicomb.engine.files.line import OpenView
from minicomb.engine.secrets import Secrets
from minicomb.errors import MinicombError, TransientError
from minicomb.protocols import MEMORY, WORKSPACE, Endpoint, Harness, ReplyEvent, usage_in
from minicomb.providers import ProviderSettings
from minicomb.settings import AgentSettings

STOP_LIMIT_S = 10
"""How long the program may take to save what it did after it was interrupted."""

TIMED_OUT = 124
"""The exit code of `timeout`, and of a command that the view ended."""

REASON_LENGTH = 1000
"""How much of an explanation goes into an error. Some services answer with a whole web page."""


class TimeIsUp(Exception):
    """A reply reached its limit, so the program was stopped."""


class ProgramKilled(TransientError):
    """A signal ended the program: a command of the agent sent it, or the sandbox ran out of memory."""


class HarnessSession:
    """One session of an agent. Each reply is one run of the harness's program."""

    def __init__(
        self,
        harness: Harness,
        view: OpenView,
        agent: AgentSettings,
        provider: ProviderSettings,
        endpoint: Endpoint,
        secrets: Secrets,
    ) -> None:
        """`endpoint` is what was made from the `provider` of the agent, and `secrets` has all keys that it may know."""
        self._harness = harness
        self._view = view
        self._name = agent.harness
        self._secrets = secrets
        self._mark = uuid4().hex
        """What the notes of the relay begin with. The agent does not know it."""
        self._relay = self._mark if provider.is_relayed else None
        self._variables = {
            "MODEL": agent.model,
            "MODEL_PROVIDER": provider.service,
            "MODEL_REGION": provider.region,
            "MODEL_COMPANY": agent.company,
            "MODEL_URL": endpoint.url,
            "MODEL_KEY": endpoint.key or "",
            "MODEL_OPTIONS": json.dumps(dict(agent.options)),
        }

    async def reply(self, message: str, *, limit_s: float, on_event: Callable[[ReplyEvent], None]) -> str:
        """Send a message, wait until the agent stops, and return its last message.

        Raise `TimeIsUp` after `limit_s`, and `TransientError` when one that failed may work if it is sent again.
        The session remembers a reply as far as it got, however it ended.
        """
        output, told = _Output(self._mark, on_event), list[ReplyEvent]()
        running = asyncio.create_task(
            self._view.exec(
                self._command(limit_s),
                cwd=WORKSPACE,
                env=self._variables,
                stdin=message,
                timeout_s=limit_s + STOP_LIMIT_S,
                on_output=output.add,
                relay=self._relay,
            )
        )
        running.add_done_callback(lambda _: output.end())
        reading = asyncio.create_task(self._read(output, on_event, told))
        try:
            done, _ = await asyncio.wait({running, reading}, timeout=limit_s, return_when=asyncio.FIRST_EXCEPTION)
            for task in (running, reading):  # When both failed, the end of the program is why `read` did.
                if task in done:
                    task.result()
            ended = await running  # After the limit, the program still saves what it did.
        finally:
            for task in (running, reading):
                task.cancel()
            await asyncio.gather(running, reading, return_exceptions=True)
            for event in () if output.has_notes else told:
                on_event(event)
        if len(done) < 2 or ended.exit_code == TIMED_OUT:
            raise TimeIsUp
        return self._reply(ended.exit_code, ended.stderr, reading.result())

    async def entries(self) -> list[Mapping[str, Any]]:
        """Everything in the session so far, as the program keeps it."""
        if self._harness.session is None:
            return []
        entries = []
        for line in (await self._view.exec(f"cat {MEMORY}/{self._harness.session}")).stdout.split("\n"):
            with suppress(ValueError):  # The program may have been killed while it wrote the last one.
                entries.append(json.loads(line))
        return [entry for entry in entries if isinstance(entry, dict)]

    def _command(self, limit_s: float) -> str:
        """The command for a reply. `timeout` interrupts the program and all that it started, as Ctrl-C does."""
        script = f"MEMORY={MEMORY}\nexport -n {' '.join(self._variables)}\n{self._harness.run}"
        return f"""\
mkdir -p {MEMORY} || exit
timeout --signal=INT {limit_s} bash -c {shlex.quote(script)}
exit  # With that, a program that a signal ended has the exit code that bash gives it."""

    async def _read(
        self, output: _Output, on_event: Callable[[ReplyEvent], None], told: list[ReplyEvent]
    ) -> ReplyEvent | None:
        """Pass the events of a reply on, and return how it ended. What the program itself says about its usage goes to
        `told`, because it counts only if no request went through the relay."""
        end = None
        async for event in self._harness.read(output.lines()):
            if event.kind in ("done", "failed"):
                end = event
            elif event.kind == "usage" and self._relay:
                told.append(event)
            else:
                on_event(event)
        return end

    def _reply(self, exit_code: int, stderr: str, end: ReplyEvent | None) -> str:
        # A text loses its keys before it is cut, because a part of a key is not recognised later.
        if end is None:
            kind = ProgramKilled if exit_code > 128 else MinicombError
            told = self._secrets.clean(stderr).strip()[-REASON_LENGTH:]
            raise kind(f"{self._name} broke off: exit code {exit_code}, {told}")
        if end.kind == "failed":
            kind = TransientError if end.may_pass else MinicombError
            raise kind(f"{self._name} failed: {self._secrets.clean(end.text)[:REASON_LENGTH]}")
        return end.text


class _Output:
    """What the program prints, which arrives in pieces that may end anywhere in a line. The notes of the relay, which
    come between, are taken out."""

    def __init__(self, mark: str, on_event: Callable[[ReplyEvent], None]) -> None:
        self._mark = mark
        self._on_event = on_event
        self.has_notes = False
        self._rest = ""
        self._lines = asyncio.Queue[str | None]()

    def add(self, piece: str) -> None:
        *lines, rest = (self._rest + piece).split("\n")
        begun = ""
        for line in lines:
            before, is_note, note = line.partition(self._mark)
            begun += before
            if is_note:
                self.has_notes = True
                self._on_event(ReplyEvent("usage", usage=usage_in(json.loads(note))))
            else:
                self._lines.put_nowait(begun)
                begun = ""
        self._rest = begun + rest

    def end(self) -> None:
        if self._rest:
            self._lines.put_nowait(self._rest)
        self._lines.put_nowait(None)

    async def lines(self) -> AsyncIterator[str]:
        while (line := await self._lines.get()) is not None:
            yield line
