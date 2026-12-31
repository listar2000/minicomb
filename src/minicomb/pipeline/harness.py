"""Runs an agent's replies in its view, in the same way for every harness."""

from __future__ import annotations

import asyncio
import json
import shlex
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import suppress
from dataclasses import replace
from typing import Any

from minicomb.engine.line import OpenView
from minicomb.engine.prices import charged
from minicomb.engine.secrets import Secrets
from minicomb.errors import MinicombError, TransientError
from minicomb.protocols import MEMORY, WORKSPACE, Endpoint, Harness, ReplyEvent, Sandbox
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
        view: OpenView | Sandbox,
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
        self._costs_url, self._key = provider.costs_url, endpoint.key
        self._variables = {
            "MODEL": agent.model,
            "MODEL_PROVIDER": provider.service,
            "MODEL_REGION": provider.region,
            "MODEL_URL": endpoint.url,
            "MODEL_KEY": endpoint.key or "",
            "MODEL_OPTIONS": json.dumps(dict(agent.options)),
        }

    async def reply(self, message: str, *, limit_s: float, on_event: Callable[[ReplyEvent], None]) -> str:
        """Send a message, wait until the agent stops, and return its last message.

        Raise `TimeIsUp` after `limit_s`, and `TransientError` when one that failed may work if it is sent again.
        The session remembers a reply as far as it got, however it ended.
        """
        output = _Output()
        running = asyncio.create_task(
            self._view.exec(
                self._command(limit_s),
                cwd=WORKSPACE,
                env=self._variables,
                stdin=message,
                timeout_s=limit_s + STOP_LIMIT_S,
                on_output=output.add,
            )
        )
        running.add_done_callback(lambda _: output.end())
        asking = list[asyncio.Task[None]]()
        reading = asyncio.create_task(self._read(output, on_event, asking))
        try:
            done, _ = await asyncio.wait({running, reading}, timeout=limit_s, return_when=asyncio.FIRST_EXCEPTION)
            for task in (running, reading):  # When both failed, the end of the program is why `read` did.
                if task in done:
                    task.result()
            ended = await running  # After the limit, the program still saves what it did.
            await asyncio.gather(*asking)  # The limit is for the agent, so this may take longer.
        finally:
            for task in (running, reading, *asking):
                task.cancel()
            await asyncio.gather(running, reading, *asking, return_exceptions=True)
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
        self, output: _Output, on_event: Callable[[ReplyEvent], None], asking: list[asyncio.Task[None]]
    ) -> ReplyEvent | None:
        """Pass the events of a reply on, and return how it ended. A cost that only the service knows follows from a
        task in `asking`."""
        end = None
        async for event in self._harness.read(output.lines()):
            if event.kind in ("done", "failed"):
                end = event
            elif event.usage.answers and self._costs_url:
                asking.append(asyncio.create_task(self._ask(event, on_event)))
            else:
                on_event(event)
        return end

    async def _ask(self, event: ReplyEvent, on_event: Callable[[ReplyEvent], None]) -> None:
        """Pass `event` on with what the service took for it, or without that if the reply breaks off meanwhile."""
        cost_usd = None
        try:
            cost_usd = await charged(event.usage.answers, self._costs_url, self._key)
        finally:
            on_event(replace(event, usage=replace(event.usage, cost_usd=cost_usd)))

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
    """What the program prints, which arrives in pieces that may end anywhere in a line."""

    def __init__(self) -> None:
        self._rest = ""
        self._lines = asyncio.Queue[str | None]()

    def add(self, piece: str) -> None:
        *lines, self._rest = (self._rest + piece).split("\n")
        for line in lines:
            self._lines.put_nowait(line)

    def end(self) -> None:
        if self._rest:
            self._lines.put_nowait(self._rest)
        self._lines.put_nowait(None)

    async def lines(self) -> AsyncIterator[str]:
        while (line := await self._lines.get()) is not None:
            yield line
