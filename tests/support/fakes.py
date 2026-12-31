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
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from minicomb.errors import FileProblem, SandboxEnded, SaveGone, TransientError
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
    """1 for the first reply of the session. One that broke off counts, also when it is asked for
    again."""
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


SAVED = ("data", "commits", "safe.json", "views")
"""What a save has of the folder of a machine."""

LATE_S = 0.2
"""How long after the end of a command its sandbox still reads what it printed."""


class FakeSandbox:
    """A temporary folder that stands for a sandbox's root. Commands run in it as local bash processes.

    In a command, an absolute path is read from that root when its first folder exists there, so
    `bash /site/build.sh` works. Inside a script file it is not, so scripts in tests use relative paths.

    It is as harsh as the protocol allows. A command that takes too long, or that is cancelled, ends all that runs in
    the sandbox, if that is not the machine of an item. What a program prints after the command that started it has
    ended is lost, and may end the program.
    """

    names: Sequence[str] = (WORKSPACE[1:], READING[1:], MEMORY[1:], "mc")
    """Folders of its root that a command may name before they exist."""

    def __init__(self, spec: SandboxSpec, root: Path) -> None:
        self.id = root.name
        self.spec = spec
        self.stopped = False
        self.place = root / "mc"
        """The local folder that stands for `/mc`."""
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
        self._check_running()
        if current:
            await current.may_save.wait()
        saved = uuid4().hex
        (to := self._root.parent / "saves" / saved).mkdir(parents=True)
        # While it copies, commits come and go. A real save is of one moment, and so better than this.
        await _copy(*(path for name in SAVED if (path := self._local(folder) / name).exists()), to)
        self._check_running()
        return saved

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
        if self.spec.kept:
            kill(command)
        else:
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


async def _copy(*paths: Path) -> None:
    """Copy all but the last into the last."""
    process = await asyncio.create_subprocess_exec("cp", "-a", *map(str, paths), stderr=subprocess.DEVNULL)
    await process.wait()


async def _end_groups(views: Iterable[str]) -> None:
    """End the control groups that these views had on an earlier machine, as if the new one had a Linux of its own.

    One is left when that machine ended in the middle of removing a box. Some versions of Linux, such as 7.0, kill
    whatever starts later in a group that was killed once, so these views would never start again."""
    for group in (Path("/sys/fs/cgroup/mc") / view for view in views):
        for _ in range(500):  # The last processes of the earlier machine may still be ending.
            if not group.exists():
                break
            for folder in sorted(group.glob("**/"), reverse=True):
                with suppress(OSError):
                    folder.rmdir()
            await asyncio.sleep(0.01)


class FakeSandboxProvider:
    """Creates sandboxes in the world's folder, which are folders of this computer, each with a box for its processes.

    From a Dockerfile it follows only the `COPY` lines, and one that copies a missing folder does not build. In the
    machine of an item, minicomb mounts file systems and makes networks, so it needs a computer that `this_machine.py`
    lets it use.
    """

    def __init__(self, **options: Any) -> None:
        self._world = current
        self._folder = self._world.folder / "machines"

    async def create(self, spec: SandboxSpec) -> FakeSandbox:
        await asyncio.sleep(0)
        if self._world.sandbox_errors:
            raise self._world.sandbox_errors.pop(0)
        save = self._folder / "saves" / (spec.saved or "")
        if not save.exists() and spec.saved:
            raise SaveGone(f"there is no save {spec.saved}")
        root = self._folder / uuid4().hex
        (root / "mc").mkdir(parents=True)
        if spec.build:
            for line in (spec.build / "Dockerfile").read_text().splitlines():
                if line.startswith("COPY "):
                    source, target = line.split()[1:]
                    if not (spec.build / source).is_dir():
                        raise FileProblem(f"the Dockerfile does not build: {line}: no such folder")
                    shutil.copytree(spec.build / source, root / target.lstrip("/"), dirs_exist_ok=True, symlinks=True)
        if spec.saved:
            await _copy(*save.iterdir(), root / "mc")
            if spec.kept:
                for path in root.glob("mc/views/*"):  # PLANTED: as if the earlier machine had ended in the middle of it
                    group = Path("/sys/fs/cgroup/mc") / path.name
                    group.mkdir(parents=True, exist_ok=True)
                    (group / "cgroup.kill").write_text("1")
            if spec.kept:
                await _end_groups(path.name for path in root.glob("mc/views/*"))
        sandbox = FakeSandbox(spec, root)
        self._world.sandboxes.append(sandbox)
        return sandbox

    async def stop(self, id: str) -> None:
        for sandbox in self._world.sandboxes:
            if sandbox.id == id:
                return await sandbox.stop()
        # It ended with the process that had started it.
        await asyncio.to_thread(shutil.rmtree, self._folder / id, ignore_errors=True)

    async def forget(self, saved: str) -> None:
        await asyncio.to_thread(shutil.rmtree, self._folder / "saves" / saved, ignore_errors=True)


class FakeHarness:
    """Runs a program that repeats its message, and then follows the script of the agent that the model is named after.

    The script edits the files in the box of the reply. A box shows them only to its own processes, so the way there
    leads through one of those. It notes each reply in `$MEMORY`, so an agent's script sees whether minicomb takes care
    of that folder.
    """

    install = "true"
    run = f"""\
readlink /proc/self/ns/mnt
mkdir -p {READING}
echo "$MODEL"; echo "$MEMORY"; pwd; cd {READING}; pwd
cat; echo ."""
    session = "replies.jsonl"

    def __init__(self) -> None:
        self._world = current

    async def read(self, output: AsyncIterator[str]) -> AsyncIterator[ReplyEvent]:
        lines = [line async for line in output]
        if len(lines) < 6:  # Something ended the program.
            return
        files, model, *folders = lines[:5]
        box = self._way_to(files)
        memory, workspace, reading = (Path(f"{box}{folder}") for folder in folders)
        message = "\n".join(lines[5:]).removesuffix("\n.").removesuffix(".")
        agent = model.split("/")[0]
        try:
            with (memory / FakeHarness.session).open("a+") as replies:
                replies.seek(0)
                number = len(replies.readlines()) + 1
                print(json.dumps({"reply": number, "message": message}), file=replies)
            session = self._world.count_session(agent, memory)
            reply = AgentReply(agent, session, number, message, workspace, reading)
            text = as_text(await self._world.take_reply(reply) or "Done.")
        except TransientError as error:
            yield ReplyEvent("failed", str(error), may_pass=True)
            return
        except OSError:
            if any(sandbox.stopped for sandbox in self._world.sandboxes):  # And with it the files of the box.
                async for _ in output:  # What happens now, the command of the reply says.
                    pass
            raise
        for part in halves(text):
            yield ReplyEvent("text", part)
        yield ReplyEvent("usage", usage=Usage(input_tokens=100, output_tokens=20, cost_usd=0.01))
        yield ReplyEvent("done", text)

    def _way_to(self, files: str) -> Path:
        """A folder of this computer that shows the file system of the reply, whose mount namespace is `files`. It is
        the same one for each reply of a session."""
        process = next(path.parents[1] for path in Path("/proc").glob("[0-9]*/ns/mnt") if _leads_to(path, files))
        view = re.search(r"/views/(\w+)", (process / "mountinfo").read_text())
        assert view
        box = self._world.folder / "boxes" / view[1]
        box.parent.mkdir(exist_ok=True)
        box.unlink(missing_ok=True)
        box.symlink_to(process / "root")
        return box


def _leads_to(link: Path, target: str) -> bool:
    with suppress(OSError):  # Processes come and go.
        return os.readlink(link) == target
    return False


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

    def check_place(self) -> None: ...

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
