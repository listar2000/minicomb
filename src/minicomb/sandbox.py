"""Sandboxes for a pipeline's own code, such as a check that builds and runs what an agent wrote."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Coroutine, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from minicomb._context import plugin, retrying, settings
from minicomb.errors import FileProblem, SettingsError, TransientError
from minicomb.protocols import Sandbox, SandboxSpec
from minicomb.workspace import Workspace

STOP_LIMIT_S = 60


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
    table = settings().sandbox(name)
    provider = plugin("sandbox", name)
    if build is not None:
        build.read("Dockerfile")  # A provider may take a missing one for a bug, but the agent has to add it.
    from_settings = build is None and image is None
    folder = table.build if from_settings else build and build.path
    spec = SandboxSpec(
        image=None if folder else image or table.image,
        build=folder,
        cpus=table.cpus if cpus is None else cpus,
        memory_mb=table.memory_mb if memory_mb is None else memory_mb,
        network=table.network if network is None else network,
        env=env or {},
        lifetime_s=table.lifetime_s,
    )
    try:
        sandbox = await retrying(lambda: provider.create(spec))
    except FileProblem as problem:
        if from_settings:
            raise SettingsError(f"sandbox.{name}: `build` does not build: {problem.reason}") from problem
        raise
    try:
        yield _RetryingSandbox(sandbox)
    finally:
        # Not even a cancellation may cut this short, because a sandbox left running costs money.
        await retrying(lambda: to_the_end(_stop(sandbox)))


class _RetryingSandbox:
    """A sandbox whose uploads and downloads are retried."""

    def __init__(self, sandbox: Sandbox) -> None:
        self._sandbox = sandbox
        self.exec = sandbox.exec
        self.stop = sandbox.stop

    async def upload(self, source: Path, target: str) -> None:
        await retrying(lambda: self._sandbox.upload(source, target))

    async def download(self, source: str, target: Path) -> None:
        await retrying(lambda: self._sandbox.download(source, target))


async def _stop(sandbox: Sandbox) -> None:
    try:
        await asyncio.wait_for(sandbox.stop(), STOP_LIMIT_S)
    except TimeoutError as error:
        raise TransientError(f"a sandbox did not stop within {STOP_LIMIT_S} seconds") from error


async def to_the_end[T](work: Coroutine[Any, Any, T]) -> T:
    """Await `work`, and when this is cancelled meanwhile, however often, raise that only once `work` has ended.

    `work` needs a limit of its own, because nothing else stops it.
    """
    # The end of a call cancels what runs in it. This task is not known to any call, so it goes on.
    task = asyncio.create_task(work)
    cancelled = None
    while not task.done():
        try:
            await asyncio.wait([task])
        except asyncio.CancelledError as error:
            cancelled = error
    if cancelled:
        raise cancelled from task.exception()
    return task.result()
