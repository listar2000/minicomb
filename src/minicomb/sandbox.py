"""Sandboxes for a pipeline's own code, such as a check that builds and runs what an agent wrote."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

from minicomb.protocols import Sandbox
from minicomb.workspace import Workspace


@asynccontextmanager
async def open_sandbox(
    name: str = "default",
    *,
    image: str | None = None,
    build: Workspace | None = None,
    cpus: float | None = None,
    memory_mb: int | None = None,
    network: bool | None = None,
    env: Mapping[str, str] | None = None,
) -> AsyncIterator[Sandbox]:
    """Create a sandbox and stop it at the end of the block, whatever happens in it.

    The settings table `sandbox.<name>` gives the provider and the values not passed here. `build` is a folder that
    holds a Dockerfile, and replaces the image. If it does not build, raise `FileProblem` with the end of the log, so
    that a check reports it to the agent. A `build` in the settings that does not build is a `SettingsError`.

    Creating it is retried, and so are its `upload` and `download`. Its `exec` is not.
    """
    raise NotImplementedError
    yield
