"""Plug-ins that do what a test's `World` says: no network, no model, no Docker.

Each implements its protocol in `minicomb.protocols` and nothing more. `World.settings` names them as
`tests.support.fakes:<class>`, so minicomb loads them the way it loads anyone's plug-in.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import shutil
import signal
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from minicomb.errors import FileProblem, TransientError
from minicomb.protocols import (
    READING,
    WORKSPACE,
    Completion,
    CompletionRequest,
    Endpoint,
    ExecResult,
    Sandbox,
    SandboxSpec,
    Trial,
    Turn,
    TurnEvent,
    Usage,
)
from minicomb.settings import AgentSettings

if TYPE_CHECKING:
    from tests.support.world import World

current: World = None  # type: ignore[assignment]
"""The world of the test that is running. Creating a `World` sets it."""

type Script = Callable[[Any], Any] | list[Any]
"""What an agent, an LLM or the trials do. A function gets the turn, request or trial and returns the reply; it may be
async, and it may raise. A list holds the replies in order, and an exception in it is raised."""


@dataclass(frozen=True)
class AgentTurn:
    """One turn, as an agent's script sees it."""

    agent: str
    chat: int
    """1 for the first chat with this agent, 2 for the second."""
    number: int
    """1 for the first turn of the chat. A turn sent again after an error keeps its number, and a stopped one counts."""
    message: str
    folder: Path
    """The local folder that stands for `/workspace`."""
    reading: Path
    """The local folder that stands for `/reading`."""

    def read(self, name: str) -> str:
        return (self.folder / name).read_text()

    def write(self, name: str, content: str) -> None:
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def exists(self, name: str) -> bool:
        return (self.folder / name).exists()


@dataclass(frozen=True)
class TrialRun:
    """One trial, as the trials' script sees it. The script returns its reward, or None for an invalid trial."""

    number: int
    task: Path
    solver: str | None
    """The solver's name, or None when the trial runs the task's own solution."""
    endpoint: Endpoint | None
    folder: Path
    """Where the trial's logs go. `reward.txt` is written there after the script."""


async def play(script: Script, moment: Any) -> Any:
    """Follow a script for one turn, request or trial."""
    reply = script(moment) if callable(script) else script.pop(0)
    if inspect.isawaitable(reply):
        reply = await reply
    if isinstance(reply, BaseException):
        raise reply
    return reply


def as_text(reply: Any) -> str:
    return reply if isinstance(reply, str) else json.dumps(reply)


def halves(text: str) -> tuple[str, str]:
    """A reply as it streams in. A real service also cuts it anywhere, even inside a key."""
    return text[: len(text) // 2], text[len(text) // 2 :]


class FakeSandbox:
    """A temporary folder that stands for a sandbox's root. Commands run in it as local bash processes.

    In a command, an absolute path is read from that root when its first folder exists there, so
    `bash /site/build.sh` works. Inside a script file it is not, so scripts in tests use relative paths.
    """

    def __init__(self, spec: SandboxSpec, root: Path) -> None:
        self.spec = spec
        self.stopped = False
        self._root = root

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
        self._check_running()
        if current and current.command_errors:
            raise current.command_errors.pop(0)
        folders = {WORKSPACE[1:], READING[1:], *(path.name for path in self._root.iterdir())}
        names = "|".join(re.escape(name) for name in folders)
        process = await asyncio.create_subprocess_exec(
            "bash",
            "-c",
            re.sub(rf"(?<![\w./-])/(?=({names})\b)", f"{self._root}/", command),
            cwd=self._local(cwd or "/"),
            env={"PATH": os.environ["PATH"], "HOME": str(self._root), **self.spec.env, **(env or {})},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        assert process.stdin and process.stdout and process.stderr
        output = asyncio.gather(_collect(process.stdout, on_output), _collect(process.stderr, None))
        try:
            process.stdin.write((stdin or "").encode())
            process.stdin.close()
            exit_code = await asyncio.wait_for(process.wait(), timeout_s)
        except TimeoutError:
            exit_code = 124
        finally:
            if process.returncode is None:
                os.killpg(process.pid, signal.SIGKILL)
        stdout, stderr = await output
        await process.wait()
        return ExecResult(exit_code, stdout, stderr)

    async def upload(self, source: Path, target: str) -> None:
        self._check_running()
        _mirror(source, self._local(target))

    async def download(self, source: str, target: Path) -> None:
        self._check_running()
        folder = self._local(source)
        if not folder.is_dir():
            raise FileProblem(f"the sandbox has no folder {source}")
        _mirror(folder, target)

    async def stop(self) -> None:
        self.stopped = True
        shutil.rmtree(self._root, ignore_errors=True)

    def _local(self, path: str) -> Path:
        return self._root / path.lstrip("/")

    def _check_running(self) -> None:
        if self.stopped:
            raise TransientError("this sandbox was stopped")


async def _collect(stream: asyncio.StreamReader, on_output: Callable[[str], None] | None) -> str:
    parts = []
    while part := await stream.read(65536):
        parts.append(part)
        if on_output:
            on_output(part.decode(errors="replace"))
    return b"".join(parts).decode(errors="replace")


def _mirror(source: Path, target: Path) -> None:
    if not source.is_dir():
        raise NotADirectoryError(source)
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(source, target, symlinks=True)


class FakeSandboxProvider:
    """Creates sandboxes in the world's folder.

    From a Dockerfile it follows only the `COPY` lines, and one that copies a missing folder does not build.
    """

    def __init__(self, **options: Any) -> None:
        self._world = current

    async def create(self, spec: SandboxSpec) -> Sandbox:
        await asyncio.sleep(0)
        if self._world.sandbox_errors:
            raise self._world.sandbox_errors.pop(0)
        root = Path(tempfile.mkdtemp(prefix="sandbox-", dir=self._world.folder)).resolve()
        if spec.build:
            for line in (spec.build / "Dockerfile").read_text().splitlines():
                if line.startswith("COPY "):
                    source, target = line.split()[1:]
                    if not (spec.build / source).is_dir():
                        raise FileProblem(f"the Dockerfile does not build: {line}: no such folder")
                    shutil.copytree(spec.build / source, root / target.lstrip("/"), dirs_exist_ok=True, symlinks=True)
        sandbox = FakeSandbox(spec, root)
        self._world.sandboxes.append(sandbox)
        return sandbox


class FakeHarness:
    """Opens chats in which the agent named in the settings follows its script."""

    def __init__(self) -> None:
        self._world = current

    async def open(self, sandbox: Sandbox, agent: AgentSettings, endpoint: Endpoint) -> FakeHarnessChat:
        await asyncio.sleep(0)
        return FakeHarnessChat(self._world, sandbox, agent.name)


class FakeHarnessChat:
    def __init__(self, world: World, sandbox: Sandbox, agent: str) -> None:
        self._world = world
        self._sandbox = sandbox
        self._agent = agent
        self._chat = world.count_chat(agent)
        self._finished_turns = 0
        self._closed = False

    async def turn(self, message: str, *, on_event: Callable[[TurnEvent], None]) -> Turn:
        if self._closed:
            raise RuntimeError("this chat was closed")
        # The folders are found through the protocol, so minicomb is free to wrap the sandbox it passes.
        folders = await self._sandbox.exec(f"mkdir -p {WORKSPACE} {READING}; cd {WORKSPACE}; pwd; cd {READING}; pwd")
        folder, reading = map(Path, folders.stdout.splitlines())
        turn = AgentTurn(self._agent, self._chat, self._finished_turns + 1, message, folder, reading)
        try:
            text = as_text(await self._world.take_turn(turn) or "Done.")
        except asyncio.CancelledError:
            self._finished_turns += 1
            raise
        for part in halves(text):
            on_event(TurnEvent("text", part))
        self._finished_turns += 1
        return Turn(text, Usage(input_tokens=100, output_tokens=20, cost_usd=0.01))

    async def close(self) -> None:
        self._closed = True


class FakeEndpoint:
    """Answers each request with the script of the LLM whose model it names."""

    def __init__(self, url: str, key: str | None = None, **options: Any) -> None:
        self.url = url
        self.key = key
        self.options = options
        self._world = current
        self._world.endpoints.append(self)

    async def complete(self, request: CompletionRequest, *, on_text: Callable[[str], None] | None = None) -> Completion:
        await asyncio.sleep(0)
        reply = await self._world.answer(request)
        if isinstance(reply, Completion):
            return reply
        if on_text:
            for part in halves(as_text(reply)):
                on_text(part)
        return Completion(as_text(reply), usage=Usage(input_tokens=100, output_tokens=20, cost_usd=0.01))


class FakeTrialRunner:
    """Gives each trial the reward that the trials' script returns."""

    def __init__(self, **options: Any) -> None:
        self._world = current

    async def run(
        self, task: Path, solver: AgentSettings | None, endpoint: Endpoint | None, *, times: int, out: Path
    ) -> Sequence[Trial]:
        return await asyncio.gather(*(self._trial(task, solver, endpoint, out) for _ in range(times)))

    async def _trial(self, task: Path, solver: AgentSettings | None, endpoint: Endpoint | None, out: Path) -> Trial:
        number = len(self._world.trial_runs) + 1
        folder = out / f"fake-{number}"
        folder.mkdir(parents=True)
        run = TrialRun(number, task, solver.name if solver else None, endpoint, folder)
        reward = await self._world.run_trial(run)
        (folder / "reward.txt").write_text(str(reward))
        return Trial(reward, folder, None if reward is not None else "the trial's sandbox died")
