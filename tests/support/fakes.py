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
import subprocess
import tempfile
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from minicomb.errors import FileProblem, SandboxEnded, TransientError
from minicomb.harbor import Trial
from minicomb.protocols import (
    MEMORY,
    READING,
    WORKSPACE,
    Completion,
    CompletionRequest,
    Endpoint,
    ExecResult,
    ReplyEvent,
    Sandbox,
    SandboxSpec,
    Usage,
)
from minicomb.settings import AgentSettings
from minicomb.waiting import to_the_end
from tests.support import box

if TYPE_CHECKING:
    from tests.support.world import World

current: World = None  # type: ignore[assignment]
"""The world of the test that is running. Creating a `World` sets it."""

type Script = Callable[[Any], Any] | list[Any]
"""What an agent, an LLM or the trials do. A function gets the `AgentReply`, request or trial and returns the reply; it
may be async, and it may raise. A list holds the replies in order, and an exception in it is raised."""


@dataclass(frozen=True)
class AgentReply:
    """One reply, as an agent's script sees it."""

    agent: str
    session: int
    """1 for the first session with this agent, 2 for the second."""
    number: int
    """1 for the first reply of the session. One that is asked for again after an error keeps its number, and a
    stopped one counts."""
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
    """Follow a script for one reply, request or trial."""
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


LATE_S = 0.2
"""How long after the end of a command its sandbox still reads what it printed."""


class FakeSandbox:
    """A temporary folder that stands for a sandbox's root. Commands run in it as local bash processes.

    In a command, an absolute path is read from that root when its first folder exists there, so
    `bash /site/build.sh` works. Inside a script file it is not, so scripts in tests use relative paths.

    It is as harsh as the protocol allows. A command that takes too long, or that is cancelled, ends all that runs in
    the sandbox. What a program prints after the command that started it has ended is lost, and may end the program.
    """

    names: Sequence[str] = (WORKSPACE[1:], READING[1:], MEMORY[1:])
    """Folders of its root that a command may name before they exist."""

    def __init__(self, spec: SandboxSpec, root: Path) -> None:
        self.id = root.name
        self.spec = spec
        self.stopped = False
        self._root = root
        self._box: box.Box | None = None
        self._running: set[asyncio.subprocess.Process] = set()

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
        folders = {*self.names, *(path.name for path in self._root.iterdir())}
        names = "|".join(re.escape(name) for name in folders)
        folder = self._local(cwd or "/")
        program = ["bash", "-c", re.sub(rf"(?<![\w./-])/(?=({names})\b)", f"{self._root}/", command)]
        if box.IS_POSSIBLE:
            self._box = self._box or box.Box()
            program = self._box.join(folder, *program)

        process: asyncio.subprocess.Process | None = None

        async def start() -> None:
            nonlocal process
            process = await asyncio.create_subprocess_exec(
                *program,
                cwd=folder,
                env={"PATH": os.environ["PATH"], "HOME": str(self._root), **self.spec.env, **(env or {})},
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
            self._running.add(process)

        try:
            # When a start is cancelled, asyncio in Python 3.12 waits for all that the program has started itself.
            await to_the_end(start())
            assert process and process.stdin and process.stdout and process.stderr
            output = asyncio.gather(_collect(process.stdout, on_output), _collect(process.stderr, None))
            process.stdin.write((stdin or "").encode())
            process.stdin.close()
            exit_code = None
            try:
                async with asyncio.timeout(timeout_s):
                    while (exit_code := process.returncode) is None:  # Its `wait` also waits for all of its output.
                        await asyncio.sleep(0.002)
            except TimeoutError:
                exit_code = 124
                self._cut_off(process)
            await asyncio.wait([output], timeout=LATE_S)
            process._transport.close()  # Nothing else closes it while a program in the background holds the output.
            stdout, stderr = await output
        except BaseException as error:
            if process:
                self._cut_off(process)
            if isinstance(error, OSError):  # Its folder may be gone.
                self._check_running()
            raise
        self._running.discard(process)
        self._check_running()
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
        for path in target.rglob("*"):  # As with `docker cp`, which gives times in whole seconds.
            os.utime(path, (path.lstat().st_mtime // 1,) * 2, follow_symlinks=False)

    async def save(self, folder: str, keep_s: float) -> str:
        raise NotImplementedError("its provider says that it cannot save")

    async def restart(self) -> None:
        """End everything that runs in it, and keep its files."""
        self._check_running()
        self._end_all()

    async def stop(self) -> None:
        self.stopped = True
        self._end_all()
        # Python before 3.13 cannot remove folders that are a thousand deep.
        subprocess.run(["rm", "-rf", self._root], check=False)

    def lose(self) -> None:
        """End it without a warning, as a platform may."""
        self.stopped = True
        self._end_all()

    def _cut_off(self, command: asyncio.subprocess.Process) -> None:
        self._end_all()

    def _end_all(self) -> None:
        for process in self._running:  # On a Mac, this is all that can be ended.
            kill(process)
        self._running.clear()
        if self._box:
            self._box.end()
            self._box = None

    def _local(self, path: str) -> Path:
        return self._root / path.lstrip("/")

    def _check_running(self) -> None:
        if self.stopped:
            raise SandboxEnded("this sandbox has ended")


def kill(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)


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

    mounts = False
    saves = False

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

    async def stop(self, id: str) -> None:
        for sandbox in self._world.sandboxes:
            if sandbox.id == id:
                await sandbox.stop()

    async def forget(self, saved: str) -> None:
        """There are no saves."""


class FakeHarness:
    """Runs a program that repeats its message, and then follows the script of the agent that the model is named after.

    It notes each reply in `$MEMORY`, so an agent's script sees whether minicomb takes care of that folder.
    """

    install = "true"
    run = f"""\
mkdir -p {READING}
echo "$MODEL"; echo "$MEMORY"; pwd; cd {READING}; pwd
cat; echo ."""
    session = "replies.jsonl"

    def __init__(self) -> None:
        self._world = current

    async def read(self, output: AsyncIterator[str]) -> AsyncIterator[ReplyEvent]:
        model, *folders = [await anext(output) for _ in range(4)]
        memory, workspace, reading = map(Path, folders)
        message = "\n".join([line async for line in output]).removesuffix("\n.").removesuffix(".")
        agent = model.split("/")[0]
        with (memory / FakeHarness.session).open("a+") as replies:
            replies.seek(0)
            number = len(replies.readlines()) + 1
            print(json.dumps({"reply": number, "message": message}), file=replies)
        reply = AgentReply(agent, self._world.count_session(agent, memory), number, message, workspace, reading)
        try:
            text = as_text(await self._world.take_reply(reply) or "Done.")
        except TransientError as error:
            yield ReplyEvent("failed", str(error), may_pass=True)
            return
        for part in halves(text):
            yield ReplyEvent("text", part)
        yield ReplyEvent("usage", usage=Usage(input_tokens=100, output_tokens=20, cost_usd=0.01))
        yield ReplyEvent("done", text)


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

    async def check(self, *_: Any) -> None: ...

    def __init__(self, **options: Any) -> None:
        self._world = current

    async def run(
        self,
        task: Path,
        solver: AgentSettings | None,
        endpoint: Endpoint | None,
        *,
        times: int,
        out: Path,
        forget: Callable[[], None],
        on_ended: Callable[[int], None] | None = None,
    ) -> Sequence[Trial]:
        forget()  # An interrupted start may have left some. This one repeats them.
        return await asyncio.gather(*(self._trial(task, solver, endpoint, out) for _ in range(times)))

    async def _trial(self, task: Path, solver: AgentSettings | None, endpoint: Endpoint | None, out: Path) -> Trial:
        number = len(self._world.trial_runs) + 1
        folder = out / f"fake-{number}"
        folder.mkdir(parents=True)
        run = TrialRun(number, task, solver.name if solver else None, endpoint, folder)
        reward = await self._world.run_trial(run)
        (folder / "reward.txt").write_text(str(reward))
        return Trial(reward, folder, None if reward is not None else "the trial's sandbox died")
