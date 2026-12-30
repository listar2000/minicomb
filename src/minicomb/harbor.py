"""Checks and solver trials for Harbor tasks. Each works on a workspace that is a task; use `at` for a subfolder."""

from __future__ import annotations

import asyncio
import os
import shutil
import tomllib
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from functools import partial
from importlib.metadata import distributions
from inspect import signature
from pathlib import Path, PurePosixPath
from typing import Any

from minicomb.engine.context import (
    agent_settings,
    answered,
    at_work,
    emit,
    emit_usage,
    kept_folder,
    outlives_machine,
    plugin,
    retrying,
    saved_call,
)
from minicomb.engine.waiting import in_thread
from minicomb.errors import FileProblem, MinicombError, SettingsError
from minicomb.folders import copy_folder, new_folder
from minicomb.patterns import checked
from minicomb.pipeline.agent import Agent
from minicomb.pipeline.checks import Check, check
from minicomb.pipeline.sandbox import exact_copy, version_of
from minicomb.protocols import Trial, Usage
from minicomb.workspace import KeptFolder, Version, Workspace, awaited, kept_version


@dataclass(frozen=True)
class Trials:
    """A solver's trials at one task."""

    trials: Sequence[Trial]
    logs: Version
    """`summary.md`, and each trial's `folder`, named `trial-1`, `trial-2` and so on. Pass it as `reading`. It is in the
    record on this computer, and an agent's sandbox gets it when the agent starts."""

    @property
    def valid(self) -> int:
        return sum(trial.valid for trial in self.trials)

    @property
    def passes(self) -> int:
        return sum(trial.passed for trial in self.trials)

    @property
    def pass_rate(self) -> float:
        """The share of valid trials that passed. It raises `ZeroDivisionError` when none was valid."""
        return self.passes / self.valid


@awaited
async def solve(
    task: Workspace | Version | Path,
    solver: Agent | None,
    *,
    times: int,
    replacements: int = 0,
    allow_fewer: bool = False,
) -> Trials:
    """Have `solver` try the task `times` times, each in a new sandbox. None runs the task's own solution instead.

    A solver never gets `solution/` or `tests/`. docs/settings.md says what a solver's settings mean.

    An invalid trial says nothing about the task, so up to `replacements` more trials replace invalid ones. If there
    are still fewer than `times` valid trials, raise `MinicombError`, or return what there is with `allow_fewer`.
    """
    if not isinstance(solver, Agent | None):
        raise TypeError(f'a solver has to be an agent, as in `Agent("solver")`, and not {solver!r}')
    name = solver.name if solver else "solution"
    if solver and agent_settings(solver.name).pass_env:
        raise SettingsError(
            f"agent.{solver.name}: a solver cannot have `pass_env`, because Harbor makes its sandbox; name what Harbor "
            "needs in `pass_env` in [trials]"
        )
    if solver and agent_settings(solver.name).env:
        raise SettingsError(
            f"agent.{solver.name}: a solver cannot have `env`, because Harbor makes its sandbox; leave it out"
        )
    files = version_of(task)

    async def body(*_: object) -> tuple[Sequence[Trial], Version]:
        folder = await exact_copy(files, *(["!solution/"] if solver else []))
        outlives_machine()
        with at_work(agent_settings(solver.name) if solver else None):
            trials = await _run_trials(folder, solver, name, times, replacements)
            if _valid(trials) < times and not allow_fewer:
                errors = dict.fromkeys(_error(trial) for trial in trials if not trial.valid)
                who = f"agent.{solver.name}" if solver else "the task's own solution"
                raise MinicombError(
                    f"only {_valid(trials)} of {len(trials)} trials of {who} got a reward, and {times} have to. "
                    f"The others: {'; '.join(errors)}"
                )
        return trials, await _keep_logs(trials, name)

    arguments = {
        "task": files,
        "solver": solver,
        "turn_timeout_s": agent_settings(solver.name).turn_timeout_s if solver else None,
        "times": times,
        "replacements": replacements,
        "allow_fewer": allow_fewer,
    }
    trials, logs = await saved_call(
        "solve", None, arguments, body, sees=(), reuse=lambda ran: "always" if _valid(ran[0]) >= times else "never"
    )
    assert isinstance(logs.source, KeptFolder)
    folder = logs.source.path
    return Trials(tuple(replace(trial, folder=folder / f"trial-{n}") for n, trial in enumerate(trials, 1)), logs)


def _valid(trials: Sequence[Trial]) -> int:
    return sum(trial.valid for trial in trials)


async def _run_trials(
    task: Path, solver: Agent | None, name: str, times: int, replacements: int = 0
) -> Sequence[Trial]:
    """Trials of a task on this computer. `name` is what the record calls them."""
    settings = agent_settings(solver.name) if solver else None
    endpoint = plugin("provider", settings.provider) if settings else None
    runner = plugin("trials")
    trials: list[Trial] = []

    async def run(count: int) -> Sequence[Trial]:
        # The runner may write into the task, so each run gets its own copy.
        copy = new_folder()
        await in_thread(copy_folder, task, copy)
        before = len(trials)

        def on_ended(ended: int) -> None:
            emit("trials_ended", ended=before + ended, trials=before + count)

        # A single trial has no progress to show, and a trial runner may be older than this argument.
        followed = times > 1 and "on_ended" in signature(runner.run).parameters
        spent = [Usage()]  # Trials may have run before an error or a cancellation, and then nobody knows the cost.
        try:
            async with kept_folder("harbor", name) as out:
                emit("trials_started", folder=f"harbor/{out.name}")
                if followed:
                    on_ended(0)
                    ran = await runner.run(copy, settings, endpoint, times=count, out=out, on_ended=on_ended)
                else:
                    ran = await runner.run(copy, settings, endpoint, times=count, out=out)
            spent = [trial.usage or Usage() for trial in ran]
            if settings and any(trial.valid for trial in ran):  # Without answers there is no reward.
                answered(settings)
            return ran
        finally:
            if followed:
                emit("trials_ended", ended=0, trials=0)
            if settings:  # The task's own solution uses no model.
                for usage in spent:
                    emit_usage(settings, usage)

    emit("solve_started", agent=name, model=settings.model if settings else "")
    while count := min(times - _valid(trials), times + replacements - len(trials)):
        trials += await retrying(partial(run, count))
    passed = sum(trial.passed for trial in trials)
    emit("solve_ended", agent=name, passed=passed, valid=_valid(trials), trials=len(trials))
    # Harbor's errors name files in the folder where the trial ran, whose path differs each time.
    return [replace(trial, error=trial.error and trial.error.replace(f"{trial.folder}/", "")) for trial in trials]


async def _keep_logs(trials: Sequence[Trial], name: str) -> Version:
    """The folders of the trials side by side, and a summary. Harbor's own web page needs them where they are."""

    def link(source: str, target: str) -> None:
        try:
            os.link(source, target)  # So that nothing is stored twice.
        except OSError:  # Docker may leave files of root, and not every file system can do it.
            shutil.copy2(source, target)

    async with kept_folder("logs", name) as logs:
        for n, trial in enumerate(trials, 1):
            folder = logs / f"trial-{n}"
            await in_thread(shutil.copytree, trial.folder, folder, symlinks=True, copy_function=link)
        (logs / "summary.md").write_text(await _summary(trials))
    return kept_version(logs)


async def _summary(trials: Sequence[Trial]) -> str:
    """How the trials ended, for an agent that will improve the task, and where to read more."""
    passes = sum(trial.passed for trial in trials)
    parts = [
        f"# {passes} of {len(trials)} trials passed",
        "Each trial has a folder here. `agent/` has what the solver did, `verifier/` what the tests printed, and "
        "`artifacts/` the files that were kept of its work. If the task has steps, look in `steps/`.",
    ]
    for n, trial in enumerate(trials, 1):
        if not trial.valid:
            outcome = f"It got no reward, so it says nothing about how hard the task is: {_error(trial)}"
        else:
            outcome = f"It {'passed' if trial.passed else 'failed'} with a reward of {trial.reward}."
        parts.append(f"## trial-{n}\n\n{outcome}{await _printed(trial)}")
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
    folder = await exact_copy(ws.version)
    links = await in_thread(_links_out, folder)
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
        wrong = await in_thread(_wrong_settings, config)
        for problem in wrong:
            yield problem
        if not (missing or links or wrong) and (refusal := await in_thread(_refusal, folder)):
            yield refusal


def _links_out(task: Path) -> list[str]:
    root = os.path.realpath(task)
    links = (path for path in task.rglob("*") if path.is_symlink())
    return sorted(
        path.relative_to(task).as_posix() for path in links if not Path(os.path.realpath(path)).is_relative_to(root)
    )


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
    trial, printed = await _try_solution(ws, "oracle_passes")
    if not trial.valid:
        return f"The task's own solution got no reward: {_error(trial)}{printed}"
    if not trial.passed:
        return f"The task's own solution got a reward of {trial.reward}, but it has to get 1.{printed}"


@check
async def noop_fails(ws: Workspace) -> str | None:
    """A solution that does nothing earns less than the full reward, and the tests do grade it."""
    await ws.write("solution/solve.sh", "#!/bin/sh\n")
    return await _has_to_fail(ws, "noop_fails", "A solution that does nothing")


def solution_fails(name: str, *, task: str = ".") -> Check:
    """As `noop_fails`, for a wrong solution you wrote. `name` is a file to use as `solve.sh`, or a folder to use as
    `solution/`, and `task` is the task's folder. Both are relative to the workspace."""
    sees = None if PurePosixPath(task) == PurePosixPath(".") else checked([name, task])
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
    return await _has_to_fail(ws.at(task), "solution_fails", f"The wrong solution {name}")


async def _has_to_fail(ws: Workspace, name: str, who: str) -> str | None:
    trial, printed = await _try_solution(ws, name)
    if not trial.valid:
        return (
            f"{who} got no reward. The tests have to give wrong work a reward below 1, and not stop before that. "
            f"What went wrong: {_error(trial)}{printed}"
        )
    if trial.passed:
        return f"{who} got the full reward, so the tests do not notice that the work is not done.{printed}"


async def _try_solution(ws: Workspace, name: str) -> tuple[Trial, str]:
    """One trial of the task's solution, and the end of what the solution and the tests printed."""
    [trial] = await _run_trials(await exact_copy(ws.version), None, name, times=1)
    return trial, await _printed(trial)


_MOST_FILES = 10


async def _printed(trial: Trial) -> str:
    """Why a graded trial ended early, and the end of what the task's own solution and the tests wrote."""
    files = kept_version(trial.folder)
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
