"""Clean sandboxes, in which nobody has worked yet, for a pipeline that has to know that something works anywhere."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

from minicomb.engine.context import emit, plugin, retrying, settings
from minicomb.engine.line import entries
from minicomb.engine.plugins import spec_of
from minicomb.engine.record import readable
from minicomb.engine.trees import File
from minicomb.errors import FileProblem, MinicombError, SettingsError, TransientError
from minicomb.patterns import checked
from minicomb.protocols import ExecResult, Sandbox, SandboxSpec
from minicomb.waiting import in_thread, to_the_end
from minicomb.workspace import KeptFolder, Version, Workspace

STOP_LIMIT_S = 60


@asynccontextmanager
async def open_sandbox(
    name: str = "default",
    *,
    image: str | None = None,
    build: Workspace | Version | Path | None = None,
    cpus: float | None = None,
    memory_mb: int | None = None,
    network: bool | None = None,
    env: Mapping[str, str] | None = None,
) -> AsyncIterator[Sandbox]:
    """Create a clean sandbox, without the item's files, and stop it at the end of the block, whatever happens in it.

    The settings table `sandbox.<name>` gives the provider and the values not passed here. `build` is a folder that
    holds a Dockerfile, and replaces the image. If it does not build, raise `FileProblem` with the end of the log, so
    that a check reports it to the agent. A `build` in the settings that does not build is a `SettingsError`.

    Creating it is retried, and so are its `upload` and `download`. Its `exec` is not: if the connection breaks there, a
    check runs again, and in a step the item fails.

    ```python
    async with open_sandbox(build=ws.at("site"), network=False) as sandbox:
        result = await sandbox.exec("make -C /site", timeout_s=300)
    ```
    """
    table = settings().sandbox(name)
    folder = None
    if build is not None:
        files = version_of(build)
        await files.read_bytes("Dockerfile")  # If it is missing, that is a problem for the agent, and not a bug.
        folder = await exact_copy(files)
    from_settings = build is None and image is None
    spec = spec_of(table)
    if not from_settings:
        spec = replace(spec, image=None if folder else image, build=folder)
    spec = replace(
        spec,
        cpus=table.cpus if cpus is None else cpus,
        memory_mb=table.memory_mb if memory_mb is None else memory_mb,
        network=table.network if network is None else network,
        env=env or {},
    )
    async with _opened(name, spec, from_settings=from_settings) as sandbox:
        yield sandbox


def version_of(files: Workspace | Version | Path) -> Version:
    """The files as they are now, wherever they are. Raise `MinicombError` for a path that is no folder."""
    if isinstance(files, Path) and not files.is_dir():
        raise MinicombError(f"{files} is not a folder on this computer")
    if isinstance(files, Workspace):
        return files.version
    return Version(KeptFolder(files)) if isinstance(files, Path) else files


async def exact_copy(files: Version, *patterns: str) -> Path:
    """A copy on this computer of what the patterns cover, also with the links that lead out of the folder. `fetch`
    leaves those out, because Python would follow them here. But an image may need one, and a task with one has to be
    refused. So do not read anything in this copy without looking for links."""
    folder = await files.fetch(*patterns)
    await in_thread(_add_links, folder, await entries(files, checked(patterns or None)))
    return folder


def _add_links(folder: Path, files: Iterable[File]) -> None:
    for file in files:
        path = folder / file.name
        if file.link is not None and not os.path.lexists(path):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(file.link)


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
        # If this process is killed, the next run finds the sandbox in the record and stops it.
        table = settings().sandbox(name)
        emit("machine_runs", id=sandbox.id, use=table.use, options=readable(table.options))
        yield _RetryingSandbox(sandbox)
    finally:
        await _stop(sandbox)


class _RetryingSandbox:
    """A sandbox whose uploads and downloads are retried."""

    def __init__(self, sandbox: Sandbox) -> None:
        self.id = sandbox.id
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

    async def save(self, folder: str, keep_s: float) -> str:
        return await self._sandbox.save(folder, keep_s)

    async def restart(self) -> None:
        await self._sandbox.restart()

    async def stop(self) -> None:
        await self._sandbox.stop()


async def _stop(sandbox: Sandbox) -> None:
    """Stop `sandbox`, because one left running costs money. A cancellation comes through only after that."""

    async def stop() -> None:
        try:
            await asyncio.wait_for(sandbox.stop(), STOP_LIMIT_S)
        except TimeoutError as error:
            raise TransientError(f"a sandbox did not stop within {STOP_LIMIT_S} seconds") from error
        emit("machine_stopped", id=sandbox.id)

    try:
        await retrying(lambda: to_the_end(stop()))
    except asyncio.CancelledError as cancelled:
        # It may have ended the retries, so try once more. Stopping twice is fine.
        try:
            await to_the_end(stop())
        except Exception as error:
            raise cancelled from error
        raise
