"""How the tests get a history, and break its machine."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from functools import partial
from itertools import chain
from pathlib import Path
from typing import Any

from minicomb.engine.files.home import History
from minicomb.engine.secrets import Secrets
from minicomb.protocols import SandboxProvider, SandboxSpec
from tests.support.twice import KEY, repeat


class Machines:
    """A `Maker` whose machines are sandboxes of `provider`."""

    def __init__(self, provider: SandboxProvider, spec: SandboxSpec) -> None:
        self._provider, self._spec = provider, spec
        self._records: dict[History, Path] = {}
        self._running: dict[History, list[str]] = {}
        """The IDs of its sandboxes that are not stopped yet."""
        self._saves: dict[Path, tuple[str, str, float]] = {}
        """The last save of each record, and when the engine began it: when it asked what is complete."""

    async def make(self, record: Path, on_lost: Callable[[str], None] = lambda why: None) -> History:
        record.mkdir(parents=True, exist_ok=True)
        running: list[str] = []

        def on_machine(id: str, runs: bool) -> None:
            if runs:
                running.append(id)
            elif id in running:
                running.remove(id)

        began = 0.0

        def on_saved(save: str, settings: str, seconds: float) -> None:
            self._saves[record] = save, settings, began

        history = History(
            folder=record,
            provider=self._provider,
            spec=lambda: self._spec,
            secrets=Secrets([KEY]),
            repeat=repeat,
            saved=self._saves[record][:2] if record in self._saves else None,
            on_machine=on_machine,
            on_saved=on_saved,
            on_lost=on_lost,
        )
        ask = history.views.ask

        async def ask_and_note(do: str, **arguments: Any) -> dict[str, Any]:
            nonlocal began
            if do == "name_safe":  # It may take seconds on a busy computer, and what is made meanwhile can be missing.
                began = time.monotonic()
            return await ask(do, **arguments)

        history.views.ask = ask_and_note  # type: ignore[method-assign]
        self._records[history], self._running[history] = record, running
        return history

    async def lose(self, history: History) -> float:
        for id in list(self._running[history]):
            await self._provider.stop(id)
        return self._saves.get(self._records[history], ("", "", 0.0))[2]

    async def outside(self, history: History, command: str) -> str:
        return (await history.views.machine.exec(command)).stdout

    async def stop_all(self) -> None:
        """Stop every machine and delete every save. Whoever makes one of these calls it at the end."""
        async with asyncio.TaskGroup() as group:
            for id in chain(*self._running.values()):
                group.create_task(repeat(partial(self._provider.stop, id)))
            for save, *_ in self._saves.values():
                group.create_task(repeat(partial(self._provider.forget, save)))

    async def crash(self, history: History) -> None:
        if history.views.machine:
            await history.views.machine.exec("pkill -9 -f /mc.helper")
