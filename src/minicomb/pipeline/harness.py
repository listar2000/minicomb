"""Runs an agent's turns in its sandbox, in the same way for every harness."""

from __future__ import annotations

import asyncio
import json
import shlex
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import suppress
from typing import Any

from minicomb.errors import MinicombError, TransientError
from minicomb.protocols import MEMORY, WORKSPACE, Endpoint, Harness, Sandbox, TurnEvent
from minicomb.providers import ProviderSettings
from minicomb.settings import AgentSettings

STOP_LIMIT_S = 10
REASON_LENGTH = 1000
"""How much of an explanation goes into an error. Some services answer with a whole web page."""

STOPPING = f"{MEMORY}.stopping"
"""A file that is there while a turn is being stopped."""

SETUP = """\
set -euo pipefail
command -v curl > /dev/null || { apt-get update && apt-get install -y curl ca-certificates; }
"""

STOP = f"""\
touch {STOPPING}
kill -INT -- -"$PROCESS"
for _ in {{1..{STOP_LIMIT_S * 10}}}; do
    kill -0 "$PROCESS" 2> /dev/null || break
    sleep 0.1
done
"""


def setup_of(harness: Harness) -> str:
    """What the image of an agent's sandbox needs."""
    return SETUP + harness.install


class HarnessChat:
    """One conversation of an agent. Each turn is one run of the harness's program."""

    def __init__(
        self, harness: Harness, sandbox: Sandbox, agent: AgentSettings, provider: ProviderSettings, endpoint: Endpoint
    ) -> None:
        """`endpoint` is what was made from the `provider` of the agent."""
        self._harness = harness
        self._sandbox = sandbox
        self._name = agent.harness
        self._key = endpoint.key
        self._variables = {
            "MODEL": agent.model,
            "MODEL_PROVIDER": provider.service,
            "MODEL_REGION": provider.region,
            "MODEL_URL": endpoint.url,
            "MODEL_KEY": endpoint.key or "",
            "MODEL_OPTIONS": json.dumps(dict(agent.options)),
        }
        self._remembered = 0
        """How many turns the chat remembers."""

    async def turn(self, message: str, *, on_event: Callable[[TurnEvent], None]) -> str:
        """Send a message, wait until the agent stops, and return its last message.

        Raise `TransientError` when the turn may work if it is sent again. The chat forgets a turn that failed. It
        remembers one that was cancelled, as far as it got.
        """
        output = _Output()
        running = asyncio.create_task(
            self._sandbox.exec(self._command(), cwd=WORKSPACE, env=self._variables, stdin=message, on_output=output.add)
        )
        running.add_done_callback(lambda _: output.end())
        reading = asyncio.create_task(self._read(output, on_event))
        try:
            done, _ = await asyncio.wait({running, reading}, return_when=asyncio.FIRST_EXCEPTION)
            for task in done:
                task.result()
            reply = self._reply(running.result().exit_code, running.result().stderr, reading.result())
        except asyncio.CancelledError:
            if output.process is not None:
                self._remembered += 1
                if not running.done():
                    await self._interrupt(output.process)
            raise
        finally:
            # This also kills what the turn has left, because a call that is stopped here has not ended by itself.
            running.cancel()
            reading.cancel()
            await asyncio.gather(running, reading, return_exceptions=True)
        self._remembered += 1
        return reply

    async def session(self) -> list[Mapping[str, Any]]:
        """Everything in the chat so far, as the program keeps it."""
        if self._harness.session is None:
            return []
        entries = []
        for line in (await self._sandbox.exec(f"cat {MEMORY}/{self._harness.session}")).stdout.split("\n"):
            with suppress(ValueError):  # The program may have been killed while it wrote the last one.
                entries.append(json.loads(line))
        return [entry for entry in entries if isinstance(entry, dict)]

    def _command(self) -> str:
        """The command for a turn. Its first line of output is the ID of the program's process."""
        before = f"{MEMORY}.before-{self._remembered}"
        script = f"MEMORY={MEMORY}\nexport -n {' '.join(self._variables)}\necho $$\n{self._harness.run}"
        # `set -m` gives the program a process group of its own, so that all of it can be interrupted. The command of a
        # turn that is being stopped does not end by itself, because only then what it started is killed with it. So the
        # program runs in the background: bash itself would end with one that an interrupt has killed.
        return f"""\
rm -f {STOPPING}
if [[ -e {before} ]]; then  # The same turn failed earlier.
    rm -rf {MEMORY} && cp -a {before} {MEMORY}
else
    mkdir -p {MEMORY} && rm -rf {MEMORY}.* && cp -a {MEMORY} {MEMORY}.copy && mv {MEMORY}.copy {before}
fi || exit
program={shlex.quote(script)}
set -m
bash -c "$program" <&0 &
wait $!
code=$?
[[ ! -e {STOPPING} ]] || sleep {STOP_LIMIT_S * 2}
exit $code"""

    async def _read(self, output: _Output, on_event: Callable[[TurnEvent], None]) -> TurnEvent | None:
        """Pass the events of a turn on, and return how it ended."""
        end = None
        async for event in self._harness.read(output.lines()):
            if event.kind in ("reply", "failed"):
                end = event
            else:
                on_event(event)
        return end

    def _reply(self, exit_code: int, stderr: str, end: TurnEvent | None) -> str:
        if end is None:
            # A signal ended it, for example because the sandbox ran out of memory.
            kind = TransientError if exit_code > 128 else MinicombError
            raise kind(f"{self._name} broke off: exit code {exit_code}, {self._hide(stderr).strip()[-REASON_LENGTH:]}")
        if end.kind == "failed":
            kind = TransientError if end.may_pass else MinicombError
            raise kind(f"{self._name} failed: {self._hide(end.text)[:REASON_LENGTH]}")
        return end.text

    async def _interrupt(self, process: int) -> None:
        with suppress(MinicombError):  # The sandbox may have ended. Whatever still runs is killed next.
            await self._sandbox.exec(STOP, env={"PROCESS": str(process)}, timeout_s=STOP_LIMIT_S * 2)

    def _hide(self, text: str) -> str:
        # Before the text is cut, because a part of a key is not recognised later.
        return text.replace(self._key, "[secret]") if self._key else text


class _Output:
    """What the program prints, which arrives in pieces that may end anywhere in a line."""

    def __init__(self) -> None:
        self.process: int | None = None
        self._rest = ""
        self._lines = asyncio.Queue[str | None]()

    def add(self, piece: str) -> None:
        *lines, self._rest = (self._rest + piece).split("\n")
        for line in lines:
            if self.process is None:
                self.process = int(line)
            else:
                self._lines.put_nowait(line)

    def end(self) -> None:
        if self._rest:
            self._lines.put_nowait(self._rest)
        self._lines.put_nowait(None)

    async def lines(self) -> AsyncIterator[str]:
        while (line := await self._lines.get()) is not None:
            yield line
