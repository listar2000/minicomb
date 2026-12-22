"""Sandboxes for a pipeline's own code, such as a check that builds and runs what an agent wrote."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

from minicomb.engine.context import plugin, retrying, settings, to_the_end
from minicomb.errors import FileProblem, SettingsError, TransientError
from minicomb.protocols import ExecResult, Sandbox, SandboxSpec
from minicomb.settings import SandboxSettings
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
    if build is not None:
        build.read("Dockerfile")  # A provider may take a missing one for a bug, but the agent has to add it.
    from_settings = build is None and image is None
    spec = _spec(table)
    if not from_settings:
        spec = replace(spec, image=None if build else image, build=build and build.path)
    spec = replace(
        spec,
        cpus=table.cpus if cpus is None else cpus,
        memory_mb=table.memory_mb if memory_mb is None else memory_mb,
        network=table.network if network is None else network,
        env=env or {},
    )
    async with _opened(name, spec, from_settings=from_settings) as sandbox:
        yield sandbox


@asynccontextmanager
async def open_agent_sandbox(name: str, *, setup: str, url: str, env: Mapping[str, str]) -> AsyncIterator[Sandbox]:
    """As `open_sandbox`, for an agent. `setup` installs its harness, and `url` is where its model's service is."""
    service = urlsplit(url)
    spec = replace(_spec(settings().sandbox(name)), setup=setup, reachable=service.hostname, env=env)
    if not spec.network and (service.scheme, service.port or 443) != ("https", 443):
        raise SettingsError(
            f"sandbox.{name}: with `network = false`, an agent reaches its model only over HTTPS at port 443, and not "
            f"at {url}"
        )
    async with _opened(name, spec, from_settings=True) as sandbox:
        yield sandbox


def _spec(table: SandboxSettings) -> SandboxSpec:
    return SandboxSpec(
        image=None if table.build else table.image,
        build=table.build,
        cpus=table.cpus,
        memory_mb=table.memory_mb,
        network=table.network,
        lifetime_s=table.lifetime_s,
    )


@asynccontextmanager
async def _opened(name: str, spec: SandboxSpec, *, from_settings: bool) -> AsyncIterator[Sandbox]:
    provider = plugin("sandbox", name)
    try:
        sandbox = await retrying(lambda: provider.create(spec))
    except FileProblem as problem:
        if from_settings:
            raise SettingsError(f"sandbox.{name}: `build` does not build: {problem.reason}") from problem
        raise
    try:
        yield _RetryingSandbox(sandbox)
    finally:
        await _stop(sandbox)


class _RetryingSandbox:
    """A sandbox whose uploads and downloads are retried."""

    def __init__(self, sandbox: Sandbox) -> None:
        self._sandbox = sandbox

    async def exec(
        self,
        command: str,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        stdin: str | None = None,
        timeout_s: float | None = None,
        on_output: Callable[[str], None] | None = None,
    ) -> ExecResult:
        return await self._sandbox.exec(
            command, cwd=cwd, env=env, stdin=stdin, timeout_s=timeout_s, on_output=on_output
        )

    async def upload(self, source: Path, target: str) -> None:
        await retrying(lambda: self._sandbox.upload(source, target))

    async def download(self, source: str, target: Path) -> None:
        await retrying(lambda: self._sandbox.download(source, target))

    async def stop(self) -> None:
        await self._sandbox.stop()


async def _stop(sandbox: Sandbox) -> None:
    """Stop `sandbox`, because one left running costs money. A cancellation comes through only after that."""

    async def stop() -> None:
        try:
            await asyncio.wait_for(sandbox.stop(), STOP_LIMIT_S)
        except TimeoutError as error:
            raise TransientError(f"a sandbox did not stop within {STOP_LIMIT_S} seconds") from error

    try:
        await retrying(lambda: to_the_end(stop()))
    except asyncio.CancelledError as cancelled:
        # It may have ended the retries, so try once more. Stopping twice is fine.
        try:
            await to_the_end(stop())
        except Exception as error:
            raise cancelled from error
        raise
