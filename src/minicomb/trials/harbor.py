"""The `harbor` trial runner: runs trials with the `harbor` command. It needs the `harbor` extra."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from minicomb.protocols import Endpoint, Trial
from minicomb.settings import AgentSettings


class HarborRunner:
    def __init__(self, **options: Any) -> None:
        raise NotImplementedError

    async def run(
        self, task: Path, solver: AgentSettings | None, endpoint: Endpoint | None, *, times: int, out: Path
    ) -> Sequence[Trial]:
        raise NotImplementedError
