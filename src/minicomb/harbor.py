"""Checks and solver trials for Harbor tasks. Each works on a workspace that is a task; use `at` for a subfolder.

This file uses only what every pipeline can use, so `solve` is also the example for a service of your own."""

from __future__ import annotations

import asyncio
import os
import shutil
import tomllib
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from functools import cached_property, partial
from importlib.metadata import distributions
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from minicomb import Agent, Check, FileProblem, Job, MinicombError, Service, SettingsError, Version, Workspace, check
from minicomb.protocols import Usage
from minicomb.providers import ProviderSettings
from minicomb.settings import AgentSettings

__all__ = ["Trial", "Trials", "noop_fails", "oracle_passes", "solution_fails", "solve", "valid"]

if TYPE_CHECKING:
    from minicomb.plugins.trials.harbor import HarborRunner


@dataclass(frozen=True)
class Trial:
    """One graded try at a Harbor task. It is valid when it has a reward, and `error` says why it has none."""

    reward: float | None
    folder: Path
    """Its folder in `Trials.logs`: `result.json`, `agent/` with what the solver did, `verifier/` with what the tests
    printed, and `artifacts/`. If the task has steps, each has its own three folders in `steps/<name>/`."""
    error: str | None = None
    usage: Usage | None = None
    """What the solver spent, as Harbor says it. With None, or a `cost_usd` of None, Harbor did not say it. If Harbor
    repeated trials of a call, the first with a cost also has what the deleted ones cost."""
    judged: tuple[tuple[str, Usage], ...] = ()
    """What the judges of Harbor's rewardkit spent in the tests, each with the ID of its model."""

    @property
    def valid(self) -> bool:
        """Whether it has a reward. A trial without one says nothing about the task."""
        return self.reward is not None

    @property
    def passed(self) -> bool:
        """Whether it got the full reward, which is at least 1."""
        return self.reward is not None and self.reward >= 1


@dataclass(frozen=True)
class Trials:
    """A solver's trials at one task."""

    trials: Sequence[Trial]
    logs: Version
    """`summary.md`, which says how each trial ended, and each trial's `folder`, named `trial-1`, `trial-2` and so on.
    Pass it as `reading`."""

    @property
    def valid(self) -> int:
        """How many trials have a reward."""
        return sum(trial.valid for trial in self.trials)

    @property
    def passes(self) -> int:
        """How many trials got the full reward."""
        return sum(trial.passed for trial in self.trials)

    @property
    def pass_rate(self) -> float:
        """The share of valid trials that passed. It raises `ZeroDivisionError` when none was valid."""
        return self.passes / self.valid


def _runner_class() -> type[HarborRunner]:
    """It imports Harbor, which not everybody has installed."""
    try:
        from minicomb.plugins.trials.harbor import HarborRunner
    except ImportError as error:
        raise SettingsError(f'{error}; install minicomb with the extra "harbor"') from error
    return HarborRunner


# A saved `solve` is used again only while the source of this class is the same, docstrings and comments too. So a link
# to a guide stands at `solve` below.
class Harbor(Service[dict[str, Any]]):
    """The options are Harbor's own job configuration."""

    name = "harbor"
    resumes = True

    @cached_property
    def _runner(self) -> HarborRunner:
        return _runner_class()(**self.options, env=self.env)

    def check(self) -> None:
        self._runner.check_place()

    async def check_agent(self, agent: AgentSettings, provider: ProviderSettings) -> None:
        await self._runner.check(agent, provider)

    async def run(
        self, job: Job, solver: Agent | None, *, times: int, replacements: int = 0, allow_fewer: bool = False
    ) -> Trials:
        """Have `solver` try the task `times` times, each in a new sandbox. None runs the task's own solution instead.

        A solver never gets `solution/` or `tests/`.

        Up to `replacements` more trials replace invalid ones. If there are still fewer than `times` valid trials,
        raise `MinicombError`, or return what there is with `allow_fewer`.
        """
        if not isinstance(solver, Agent | None):
            raise TypeError(f'a solver has to be an agent, as in `Agent("solver")`, and not {solver!r}')
        if solver:
            shutil.rmtree(job.folder / "solution", ignore_errors=True)
        ran = Trials((), job.kept)
        while count := min(times - ran.valid, times + replacements - len(ran.trials)):
            more = await job.retrying(partial(self._try, job, solver, count, ran))
            ran = Trials((*ran.trials, *more), job.kept)
            invalid = len(ran.trials) - ran.valid
            job.tell(f"{ran.passes} of {ran.valid} trials passed" + (f", {invalid} invalid" if invalid else ""))
        if ran.valid < times and not allow_fewer:
            errors = dict.fromkeys(_error(trial) for trial in ran.trials if not trial.valid)
            who = f"agent.{solver.name}" if solver else "the task's own solution"
            raise MinicombError(
                f"only {ran.valid} of {len(ran.trials)} trials of {who} got a reward, and {times} have to. "
                f"The others: {'; '.join(errors)}"
            )
        job.reusable = ran.valid >= times
        (job.out / "summary.md").write_text(await _summary(ran))
        return ran

    async def _try(self, job: Job, solver: Agent | None, count: int, before: Trials) -> Sequence[Trial]:
        """Run some trials at once, each batch in a folder of its own, which `harbor view` can show."""
        settings, endpoint = job.model(solver) if solver else (None, None)
        first = len(before.trials) + 1
        out = job.out / "jobs" / f"from-{first}"  # The same after an interruption, and then Harbor goes on in it.

        def on_ended(ended: int) -> None:
            job.tell(f"{len(before.trials) + ended} of {len(before.trials) + count} trials ended")

        trials = await self._runner.run(
            job.folder,
            settings,
            endpoint,
            times=count,
            out=out,
            forget=partial(_forget, job.out, first),
            on_ended=on_ended,
        )
        counted = out / "counted"  # The cost of a batch that ended before an interruption is in the record already.
        new = () if counted.exists() else trials
        if settings:
            job.spent(*(trial.usage for trial in new), of=settings)
        for model, usage in (judge for trial in new for judge in trial.judged):
            job.spent(usage, of=model)
        counted.touch()
        return [await _keep(trial, job.out, n) for n, trial in enumerate(trials, first)]


solve = Harbor()
"""Have a solver try a Harbor task, and get its `Trials`. A trial without a reward is invalid, and does not count. With
the defaults, one is enough to raise an error.

```python
trials = await solve(ws.at("task"), Agent("solver"), times=4)
if trials.passes == 4:
    ask = "Make task/ harder. Start with /reading/trials/summary.md."
    await author.work(ws, ask, writes="task/", reading={"trials": trials.logs})
```

docs/write/harbor.md says what a task can reach, and docs/run/settings.md what a solver's settings mean.
"""


def _forget(out: Path, first: int) -> None:
    """Remove what an earlier start left of trial `first` and all after it: they were there only because of it."""
    for left in (*out.glob("trial-*"), *out.glob("jobs/from-*")):
        if int(left.name.split("-")[1]) >= first:
            shutil.rmtree(left)


async def _keep(trial: Trial, out: Path, number: int) -> Trial:
    """`_link` in a thread. Nothing stops a thread, and one that went on after a cancellation could still copy a key
    when minicomb has replaced the others. So a cancellation waits for it."""
    linking = asyncio.ensure_future(asyncio.to_thread(_link, trial, out, number))
    try:
        return await asyncio.shield(linking)
    finally:
        await asyncio.wait([linking])


def _link(trial: Trial, out: Path, number: int) -> Trial:
    """Put a trial's folder where the pipeline finds it, too. Harbor's own web page needs it where it is."""

    def link(source: str, target: str) -> None:
        try:
            os.link(source, target)  # So that nothing is stored twice.
        except OSError:  # Docker may leave files of root, and not every file system can do it.
            shutil.copy2(source, target)

    folder = Path(f"trial-{number}")
    shutil.rmtree(out / folder, ignore_errors=True)  # An interruption may have left a half of it.
    shutil.copytree(trial.folder, out / folder, symlinks=True, copy_function=link)
    # Harbor's errors name files in the folder where the trial ran, whose path differs each time.
    return replace(trial, folder=folder, error=trial.error and trial.error.replace(f"{trial.folder}/", ""))


async def _summary(ran: Trials) -> str:
    """How the trials ended, for an agent that will improve the task, and where to read more."""
    parts = [
        f"# {ran.passes} of {len(ran.trials)} trials passed",
        "Each trial has a folder here. `agent/` has what the solver did, `verifier/` what the tests printed, and "
        "`artifacts/` the files that were kept of its work. If the task has steps, look in `steps/`.",
    ]
    for trial in ran.trials:
        if not trial.valid:
            outcome = f"It got no reward, so it says nothing about how hard the task is: {_error(trial)}"
        else:
            outcome = f"It {'passed' if trial.passed else 'failed'} with a reward of {trial.reward}."
        parts.append(f"## {trial.folder}\n\n{outcome}{await _printed(ran, trial)}")
    return "\n\n".join(parts) + "\n"


def _error(trial: Trial) -> str:
    return _end(trial.error or "the trial runner gave no reason")


def _end(text: str, limit: int = 3000) -> str:
    text = text.strip()
    return text if len(text) <= limit else f"[...]{text[-limit:]}"


_FILES = ("task.toml", "instruction.md", "environment/Dockerfile", "solution/solve.sh", "tests/test.sh")


@check
async def valid(ws: Workspace) -> AsyncIterator[str]:
    """The files of a task are there, no link leads out of it, and `task.toml` parses. With the `harbor` extra, Harbor
    also has to accept the task and know every key in `task.toml`."""
    there = await asyncio.gather(*map(ws.exists, _FILES))
    missing = [name for name, is_there in zip(_FILES, there, strict=True) if not is_there]
    for name in missing:
        yield f"{name} is missing"
    folder = await ws.fetch()  # Without the links that lead out.
    links = [name for name in await ws.files() if not os.path.lexists(folder / name)]
    for name in links:
        yield f"{name} is a link that leads out of the task, so put what it leads to in its place"
    if "instruction.md" not in missing and not (await ws.read("instruction.md")).strip():
        yield "instruction.md is empty"
    if "task.toml" in missing:
        return
    try:
        config = tomllib.loads(await ws.read("task.toml"))
    except (tomllib.TOMLDecodeError, RecursionError) as error:
        yield f"task.toml does not parse: {error}"
        return
    # An import could find a folder of tasks named `harbor` instead of the package.
    if any(distributions(name="harbor")):
        wrong = await asyncio.to_thread(_wrong_settings, config)
        for problem in wrong:
            yield problem
        if not (missing or links or wrong) and (refusal := await asyncio.to_thread(_refusal, folder)):
            yield refusal


def _wrong_settings(config: Mapping[str, Any]) -> list[str]:
    from harbor.models.task.config import TaskConfig
    from pydantic import ValidationError

    try:
        # Harbor ignores a key it does not know, so a misspelled time limit would go unnoticed.
        TaskConfig.model_validate(config, extra="forbid")
    except ValidationError as error:
        unknown = "Harbor has no such setting and would ignore it; keys of your own go under [metadata]"
        return [
            f"task.toml: {'.'.join(map(str, each['loc']))}: "
            + (unknown if each["type"] == "extra_forbidden" else each["msg"].removeprefix("Value error, "))
            for each in error.errors()
        ]
    return []


def _refusal(task: Path) -> str | None:
    from harbor.models.task.task import Task

    try:
        Task(task)
    except (OSError, ValueError, RuntimeError) as error:
        # The path of this private copy means nothing to an agent, and differs each time.
        folder = str(task.resolve())
        return f"Harbor does not accept the task: {error}".replace(f"{folder}/", "").replace(folder, ".")
    return None


@check
async def oracle_passes(ws: Workspace) -> str | None:
    """The task's own solution earns the full reward."""
    trial, printed = await _try_solution(ws)
    if not trial.valid:
        return f"The task's own solution got no reward: {_error(trial)}{printed}"
    if not trial.passed:
        return f"The task's own solution got a reward of {trial.reward}, but it has to get 1.{printed}"


@check
async def noop_fails(ws: Workspace) -> str | None:
    """A solution that does nothing earns less than the full reward, and the tests do grade it."""
    await ws.write("solution/solve.sh", "#!/bin/sh\n")
    return await _has_to_fail(ws, "A solution that does nothing")


def solution_fails(name: str, *, task: str = ".") -> Check:
    """As `noop_fails`, for a wrong solution you wrote. `name` is a file to use as `solve.sh`, or a folder to use as
    `solution/`, and `task` is the task's folder. Both are relative to the workspace."""
    sees = None if PurePosixPath(task) == PurePosixPath(".") else (name, task)
    return replace(_solution_fails.bind(name=name, task=task), name="solution_fails", sees=sees)


@check
async def _solution_fails(ws: Workspace, name: str, task: str) -> str | None:
    name = name.rstrip("/")
    solution = PurePosixPath(task, "solution").as_posix()
    if not await ws.exists(f"{name}/**"):
        await ws.copy(name, f"{solution}/solve.sh")
    elif await ws.exists(f"{name}/solve.sh"):
        await ws.copy(name, solution)
    else:
        return f"{name}/solve.sh is missing"
    return await _has_to_fail(ws.at(task), f"The wrong solution {name}")


async def _has_to_fail(ws: Workspace, who: str) -> str | None:
    trial, printed = await _try_solution(ws)
    if not trial.valid:
        return (
            f"{who} got no reward. The tests have to give wrong work a reward below 1, and not stop before that. "
            f"What went wrong: {_error(trial)}{printed}"
        )
    if trial.passed:
        return f"{who} got the full reward, so the tests do not notice that the work is not done.{printed}"


async def _try_solution(ws: Workspace) -> tuple[Trial, str]:
    """One trial of the task's solution, and the end of what the solution and the tests printed."""
    ran = await solve(ws, None, times=1, allow_fewer=True)
    return ran.trials[0], await _printed(ran, ran.trials[0])


_MOST_FILES = 10


async def _printed(ran: Trials, trial: Trial) -> str:
    """Why a graded trial ended early, and the end of what the task's own solution and the tests wrote."""
    files = ran.logs.at(str(trial.folder))
    printed = ""
    if trial.valid and await files.exists("result.json"):
        result = await files.json("result.json")
        for part in (result, *(result.get("step_results") or ())):
            if fault := part.get("exception_info"):
                printed += f"\n\nIt ended early: {fault['exception_type']}: {_end(fault['exception_message'])}"
    for who, *names in (("solution", "agent/oracle.txt"), ("tests", "verifier/test-stdout.txt", "verifier/*.log")):
        # If the task has steps, each has its own files.
        found = await files.files(*names, *(f"steps/*/{name}" for name in names))
        paths = sorted(found, key=lambda path: path.endswith(".log"))  # What was printed says the most.
        for path in paths[:_MOST_FILES]:
            with suppress(FileProblem):  # It may be a link that leads out of the folder.
                text = (await files.read_bytes(path)).decode(errors="replace")
                printed += f"\n\nThe end of {path}, from the {who}:\n{_end(text)}"
        if len(paths) > _MOST_FILES:
            printed += f"\n\n{len(paths) - _MOST_FILES} more files from the {who} are not shown."
    return printed
