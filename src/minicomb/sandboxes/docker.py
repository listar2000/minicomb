"""The `docker` sandbox provider: containers on this machine, through the `docker` command."""

from __future__ import annotations

from typing import Any

from minicomb.protocols import Sandbox, SandboxSpec


class DockerProvider:
    def __init__(self, **options: Any) -> None:
        raise NotImplementedError

    async def create(self, spec: SandboxSpec) -> Sandbox:
        raise NotImplementedError
