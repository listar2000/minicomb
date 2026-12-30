"""How the tests get a history of each implementation, and break its machine."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from contextlib import nullcontext
from functools import partial
from itertools import chain
from pathlib import Path

from minicomb.engine.home import History
from minicomb.engine.secrets import Secrets
from minicomb.protocols import SandboxProvider, SandboxSpec
from tests.support.twice import KEY, repeat


class Machines:
    """A `Maker` for an implementation whose views are in sandboxes of `provider`.

    `crash` is a command that kills what works for the history there, if anything does.
    """

    def __init__(
        self,
        kind: Callable[..., object],
        provider: SandboxProvider,
        spec: SandboxSpec,
        *,
        own_system: bool,
        crash: str | None = None,
    ) -> None:
        self._kind, self._provider, self._spec, self._kill = kind, provider, spec, crash
        self.own_system = own_system
        self.keeps = not crash or provider.saves
        self.crash = self._crash if crash else None
        self._records: dict[History, Path] = {}
        self._running: dict[History, list[str]] = {}
        """The IDs of its sandboxes that are not stopped yet."""
        self._saves: dict[Path, tuple[str, float]] = {}
        """The last save of each record, and when it began."""

    async def make(self, record: Path, on_lost: Callable[[str], None] = lambda why: None) -> History:
        record.mkdir(parents=True, exist_ok=True)
        running: list[str] = []

        def on_machine(id: str, runs: bool) -> None:
            if runs:
                running.append(id)
            elif id in running:
                running.remove(id)

        history = History(
            self._kind,
            folder=record,
            provider=self._provider,
            spec=lambda name: self._spec,
            secrets=Secrets([KEY]),
            repeat=repeat,
            saved=self._saves[record][0] if record in self._saves else None,
            on_machine=on_machine,
            on_start=nullcontext,
            on_saved=lambda save, seconds: self._saves.update({record: (save, time.monotonic() - seconds)}),
            on_lost=on_lost,
        )
        self._records[history], self._running[history] = record, running
        return history

    async def lose(self, history: History) -> float:
        for id in list(self._running[history]):
            await self._provider.stop(id)
        return self._saves.get(self._records[history], ("", 0.0))[1]

    async def outside(self, history: History, command: str) -> str:
        if self.crash:
            return (await history.views.machine.exec(command)).stdout
        process = await asyncio.create_subprocess_shell(command, stdout=asyncio.subprocess.PIPE)
        try:
            return (await process.communicate())[0].decode()
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()

    async def stop_all(self) -> None:
        """Stop every machine and delete every save. Whoever makes one of these calls it at the end."""
        async with asyncio.TaskGroup() as group:
            for id in chain(*self._running.values()):
                group.create_task(repeat(partial(self._provider.stop, id)))
            for save, _ in self._saves.values():
                group.create_task(repeat(partial(self._provider.forget, save)))

    async def _crash(self, history: History) -> None:
        if history.views.machine:
            await history.views.machine.exec(self._kill)
