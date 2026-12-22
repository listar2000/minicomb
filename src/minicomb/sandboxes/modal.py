"""The `modal` sandbox provider: Modal sandboxes. It needs the `modal` extra."""

from __future__ import annotations

from typing import Any

from minicomb.protocols import Sandbox, SandboxSpec


class ModalProvider:
    def __init__(self, **options: Any) -> None:
        raise NotImplementedError

    async def create(self, spec: SandboxSpec) -> Sandbox:
        raise NotImplementedError
