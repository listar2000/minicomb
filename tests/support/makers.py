"""How the tests get a history of each implementation, and break its machine."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from functools import partial
from pathlib import Path

from minicomb.engine.history import CommitId
from minicomb.engine.home import History
from minicomb.engine.secrets import Secrets
from minicomb.protocols import SandboxProvider, SandboxSpec
from tests.support.twice import KEY, repeat


class Machines:
    """A `Maker` for an implementation whose views are in sandboxes of `provider`.

    With `crash`, a command that kills its helper there, it can also break the machine.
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
        self.lose = self._lose if crash else None
        self.running: list[str] = []
        """The machines that are not stopped yet, by their ID."""
        self._records: dict[History, Path] = {}
        self._saves: dict[Path, tuple[str, Sequence[CommitId]]] = {}

    async def make(self, record: Path) -> History:
        record.mkdir(parents=True, exist_ok=True)

        def on_machine(id: str, runs: bool) -> None:
            if runs:
                self.running.append(id)
            elif id in self.running:
                self.running.remove(id)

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
            on_saved=lambda save, seconds: self._saves.update({record: (save, ())}),
            on_lost=lambda _: None,
        )
        self._records[history] = record
        return history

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
            for id in list(self.running):
                group.create_task(repeat(partial(self._provider.stop, id)))
            for save, _ in self._saves.values():
                group.create_task(repeat(partial(self._provider.forget, save)))

    async def _crash(self, history: History) -> None:
        if history.views.machine:
            await history.views.machine.exec(self._kill)

    async def _lose(self, history: History) -> Sequence[CommitId]:
        if history.views.machine:  # One that is still starting is closed instead.
            await self._provider.stop(history.views.machine.id)
        return self._saves.get(self._records[history], ("", ()))[1]
