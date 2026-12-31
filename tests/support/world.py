"""The world outside minicomb, as one test wants it.

A test says what each agent, LLM and trial does, runs a pipeline, and looks at how each item ended:

    async def test_the_writer_writes(world):
        def writer(reply):                     # `reply` is an AgentReply
            reply.write("plan.md", "Swim.")    # it edits real files
            return "I wrote it."              # its last message; raise to fail the reply

        world.agent("writer", writer)
        world.llm("editor", [{"ok": True}])   # replies in order, or a function of the CompletionRequest

        @step
        async def pipeline(ws):
            await Agent("writer").work(ws, "Write plan.md.")

        item = await world.run_one(pipeline, {"trip.json": {"stops": ["the lake"]}})
        assert item.status == "done"
        assert item.files["plan.md"] == "Swim."
        assert len(world.replies("writer")) == 1

`world.run` does the same for several items. Calling either again resumes the run, without the folders of the items.
`world.in_step` is for a test that needs only a workspace. The `world` fixture is in `tests/conftest.py`.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from minicomb import step
from minicomb.engine.record.events import Event, RunState
from minicomb.engine.record.inputs import Entry
from minicomb.engine.record.names import RECORDS, draw, find
from minicomb.engine.record.record import Record
from minicomb.engine.run.runner import How, resume, run_pipeline
from minicomb.engine.run.step import Step
from minicomb.protocols import CompletionRequest
from minicomb.providers import ProviderSettings
from minicomb.settings import (
    AgentSettings,
    DeciderSettings,
    LLMSettings,
    RunSettings,
    SandboxSettings,
    Settings,
)
from tests.support import fakes
from tests.support.fakes import AgentReply, FakeEndpoint, FakeSandbox, Script, TrialRun, play

KEY_ENV = "MINICOMB_TEST_KEY"
"""The variable that holds the fake providers' key. The `world` fixture sets it to `KEY`."""
KEY = "sk-fake-0123456789abcdef"

type Files = Mapping[str, Any]
"""The files of a folder by name. A `Path` is where a link leads, and what is neither that, text nor bytes is JSON."""


@dataclass(frozen=True)
class Outcome:
    """How one item ended, from the files that docs/run/record.md lets anyone rely on."""

    status: str
    reason: str | None
    problems: list[str]
    value: Any
    files: dict[str, str]
    """The text of every file that the item delivered, or if it is not done, of what its pipeline had when it ended."""
    last_attempt: dict[str, str]
    """The text of every file that the loop which ended the item had."""


def add_event(out: Path, kind: str, item: str = "item", **data: object) -> None:
    """As a run writes it for an item."""
    with (out / item / "events.jsonl").open("a") as events:
        events.write(json.dumps({"kind": kind, "at": time.time(), "item": item, "data": data}) + "\n")


def queued(*ids: str, at: float = 0, pipeline: str = "pipe", **data: Any) -> list[Event]:
    """What a command writes before it runs these items."""
    data = {"by": "", "pipeline": pipeline, "rejected": False, "redo": [], **data}
    return [Event("item_queued", at, id, data=data) for id in ids]


def last_run(records: Path = RECORDS) -> Record:
    """The run that a command without a name takes."""
    return Record(find(records)[0])


def name_of(input: str) -> str:
    """The name that an item of the last run got, by that of its file or folder."""
    record = last_run()
    [name] = [id for id in record.ids() if (path := record.entry(id).path) and path.name == input]
    return name


class World:
    """Scripts for everything outside minicomb, and a count of what was asked of it."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.records = folder / "records"
        self.items = folder / "items"
        self.limits: dict[str, Any] = {}
        """Fields of `RunSettings`, such as `attempts`. Retries never wait unless this says so."""
        self.arguments: dict[str, Any] = {}
        """The settings' `pipeline` table."""
        self.sandboxes: list[FakeSandbox] = []
        """Every sandbox created so far."""
        self.sandbox_errors: list[Exception] = []
        """Raised, one for each, by the next sandboxes to be created."""
        self.command_errors: list[Exception] = []
        """Raised, one for each, by the next commands in any sandbox."""
        self.trial_runs: list[TrialRun] = []
        self.state = RunState()
        """What the last run returned."""
        self.endpoints: list[FakeEndpoint] = []
        """Every endpoint made so far."""
        self.may_save = asyncio.Event()
        """While a test has cleared it, no machine gets a save finished."""
        self.may_save.set()
        self._agents: dict[str, AgentSettings] = {}
        self._llms: dict[str, LLMSettings] = {}
        self._deciders: dict[str, DeciderSettings] = {}
        self._services: dict[str, ProviderSettings] = {}
        self._scripts: dict[str, Script] = {}
        self._trials: Script = []
        self._replies: list[AgentReply] = []
        self._requests: list[CompletionRequest] = []
        self._sessions: dict[str, list[Path]] = {}
        self._interruption: tuple[str, int, asyncio.Event] | None = None
        fakes.current = self

    @property
    def out(self) -> Path:
        """The folder of its run."""
        return self.records / "runs/the-only-run"

    # What a test sets up

    def agent(self, name: str, script: Script | None = None, **settings: Any) -> None:
        """Say what an agent does. `settings` are fields of its `AgentSettings`. A harness knows only the model, so
        `<name>/` has to stay in front of it."""
        self._scripts[name] = script or []
        if name in ("solver", "attacker") and script is None:  # Harbor runs it, so it has no script here.
            settings = {"service": "harbor", **settings}
        table = {"harness": "", "model": f"{name}/1", "provider": "fake", **settings}
        self._agents[name] = AgentSettings(name=name, **table)

    def llm(self, name: str, script: Script, **settings: Any) -> None:
        """Say what an LLM replies. Requests carry only a model, so `<name>/` has to stay in front of it."""
        self._scripts[name] = script
        self._llms[name] = LLMSettings(name=name, **{"model": f"{name}/1", "provider": "fake", **settings})

    def decider(self, name: str, url: str) -> None:
        """Say where a decider asks. A test has a local service for it, because there is no fake of one."""
        self._services[name] = ProviderSettings(name, use="proxy", url=url)
        self._deciders[name] = DeciderSettings(name=name, model="some/model", provider=name)

    def trials(self, script: Script) -> None:
        """Say which reward each trial gets."""
        self._trials = script

    @property
    def settings(self) -> Settings:
        fake = "tests.support.fakes:Fake"
        harness = f"{fake}Harness"
        providers = [
            ProviderSettings(alias, use=f"{fake}Endpoint", url="http://fake.invalid", key_env=KEY_ENV)
            for alias in ("fake", "elsewhere")
        ]
        return Settings(
            run=RunSettings(**{"retry_wait_s": 0, **self.limits}),
            agents={
                "default": AgentSettings(harness=harness, model="default/1", provider="fake"),
                **{name: replace(agent, harness=agent.harness or harness) for name, agent in self._agents.items()},
            },
            llms=self._llms,
            deciders=self._deciders,
            providers={provider.name: provider for provider in providers} | self._services,
            sandboxes={"default": SandboxSettings(use=f"{fake}SandboxProvider", cpus=1, lifetime_s=600)},
            pipeline=self.arguments,
        )

    # Running

    async def run(self, pipeline: Step, items: Mapping[str, Files] | None, **options: Any) -> dict[str, Outcome]:
        """Run a pipeline and return how each item ended. `options` are those of `run_pipeline`, or those of `resume` if
        there is a run already. Then the `items` are those that the record has.

        Their files are at the top of the workspace, unless the pipeline has an `input` of its own. If that is a file,
        each item gets only its file of that name."""
        shutil.rmtree(self.items, ignore_errors=True)
        if items:
            pipeline.input = pipeline.input or "./"
        if self.out.exists():
            hows = dict.fromkeys(Record(self.out).ids(), How(pipeline, self.settings))
            self.state = await resume(self.out, hows, **options)
            return self.outcomes()
        for name, files in (items or {}).items():
            write_files(self.items / name, files)
        entries = [Entry(folder=self.items / name) for name in sorted(items or {})]
        if items and pipeline.input and not pipeline.input.endswith("/"):
            write_files(self.items, {f"{name}.given": files[pipeline.input] for name, files in items.items()})
            entries = [Entry(file=self.items / f"{name}.given") for name in sorted(items)]
        self.state = await self.start_run(pipeline, entries or [Entry()], sorted(items or ["item"]), **options)
        return self.outcomes()

    async def start_run(
        self,
        pipeline: Step,
        entries: Sequence[Entry] = (Entry(),),
        names: Sequence[str] = ("item",),
        settings: Settings | None = None,
        **options: Any,
    ) -> RunState:
        """Call `run_pipeline`, so that the items get these names, and the run the one that `out` ends with."""
        drawn = iter([self.out.name, *names])
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr("minicomb.engine.record.names.draw", lambda: next(drawn, None) or draw())
            return await run_pipeline(pipeline, entries, self.records, settings or self.settings, **options)

    async def run_one(self, pipeline: Step, files: Files | None = None, **options: Any) -> Outcome:
        """Run a pipeline for one item, whose ID is `item`."""
        return (await self.run(pipeline, {"item": files or {}}, **options))["item"]

    async def in_step(self, use: Callable[[Any], Awaitable[Any]], files: Files | None = None) -> Outcome:
        """Run `use(ws)` as the only step of an item. An error in it is raised here too, so a test can assert in it."""
        errors = []

        @step
        async def pipeline(ws):
            try:
                await use(ws)
            except Exception as error:
                errors.append(error)
                raise

        item = await self.run_one(pipeline, files)
        for error in errors:
            raise error
        assert item.status == "done", item.reason
        return item

    async def start(
        self, pipeline: Step, items: Mapping[str, Files], *, until: asyncio.Event
    ) -> asyncio.Task[dict[str, Outcome]]:
        """Start `run` and return it, still going, once `until` is set."""
        run = asyncio.ensure_future(self.run(pipeline, items))
        waiting = asyncio.ensure_future(until.wait())
        await asyncio.wait([run, waiting], return_when=asyncio.FIRST_COMPLETED)
        waiting.cancel()
        if run.done():
            run.result()
            raise AssertionError("the run ended before the test could look at it")
        return run

    async def interrupt(self, pipeline: Step, items: Mapping[str, Files], *, agent: str, reply: int = 1) -> None:
        """Run a pipeline, and cancel the run while `agent` works on the `reply`-th reply it ever gives."""
        reached = asyncio.Event()
        self._interruption = (agent, reply, reached)
        run = await self.start(pipeline, items, until=reached)
        run.cancel()
        await asyncio.wait([run])
        self._interruption = None
        assert run.cancelled()

    def lose_machines(self) -> None:
        """End every sandbox without a warning, as a platform may, and with them the machines that hold histories.

        A script that calls this should return, so that minicomb finds out."""
        for sandbox in self.sandboxes:
            sandbox.lose()
        self.may_save.set()

    def outcomes(self) -> dict[str, Outcome]:
        """How each item that ended did so."""
        outcomes = {}
        for path in sorted(self.out.glob("*/item.json")):
            told = json.loads(path.read_text())
            if "status" not in told:  # It has not ended yet.
                continue
            fields = {name: told[name] for name in ("status", "reason", "problems", "value")}
            item = path.parent
            files = item / ("output" if told["status"] == "done" else "workspace")
            outcomes[item.name] = Outcome(
                **fields, files=read_files(files), last_attempt=read_files(item / "last-attempt")
            )
        return outcomes

    # What happened

    def replies(self, agent: str) -> list[AgentReply]:
        """Every reply of an agent, in all its sessions, including those that raised."""
        return [reply for reply in self._replies if reply.agent == agent]

    def requests(self, llm: str) -> list[CompletionRequest]:
        """Every request sent to an LLM, including those that raised."""
        return [request for request in self._requests if _llm_name(request) == llm]

    @property
    def open_sandboxes(self) -> int:
        return sum(not sandbox.stopped for sandbox in self.sandboxes)

    # What the fakes call

    def count_session(self, agent: str, memory: Path) -> int:
        """Which of the agent's sessions this is, by the folder that holds its memory."""
        sessions = self._sessions.setdefault(agent, [])
        if memory not in sessions:
            sessions.append(memory)
        return sessions.index(memory) + 1

    async def take_reply(self, reply: AgentReply) -> Any:
        self._replies.append(reply)
        if self._interruption and self._interruption[:2] == (reply.agent, len(self.replies(reply.agent))):
            self._interruption[2].set()
            await asyncio.Event().wait()
        return await play(self._script(reply.agent), reply)

    async def answer(self, request: CompletionRequest) -> Any:
        self._requests.append(request)
        return await play(self._script(_llm_name(request)), request)

    async def run_trial(self, run: TrialRun) -> float | None:
        self.trial_runs.append(run)
        return await play(self._trials, run)

    def _script(self, name: str) -> Script:
        if name not in self._scripts:
            raise LookupError(f"this test has no script for {name}")
        return self._scripts[name]


def _llm_name(request: CompletionRequest) -> str:
    return request.model.split("/")[0]


def score(points: int, *quotes: tuple[str, str], why: str = "Because.") -> dict[str, Any]:
    """A judge's entry for one criterion, quoting `(file, text)`. A whole verdict is `{"clear": score(1, ...), ...}`."""
    return {"points": points, "why": why, "quotes": [{"file": file, "text": text} for file, text in quotes]}


def write_files(folder: Path, files: Files) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, Path):
            path.symlink_to(content)
        elif isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content if isinstance(content, str) else json.dumps(content))


def read_files(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): path.read_text(errors="replace")
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }
