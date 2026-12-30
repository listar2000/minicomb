"""Checks and solver trials for Harbor tasks. Each works on a workspace that is a task; use `at` for a subfolder."""

from __future__ import annotations

import os
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from importlib.metadata import distributions
from inspect import signature
from pathlib import Path, PurePosixPath
from typing import Any

from minicomb.engine.context import (
    Start,
    agent_settings,
    answered,
    at_work,
    emit,
    emit_usage,
    in_thread,
    kept_folder,
    plugin,
    retrying,
    saved_call,
)
from minicomb.errors import MinicombError, SettingsError
from minicomb.pipeline.agent import Agent
from minicomb.pipeline.checks import Check, check
from minicomb.protocols import Trial, Usage
from minicomb.workspace import Workspace, new_folder


@dataclass(frozen=True)
class Trials:
    """A solver's trials at one task."""

    trials: Sequence[Trial]
    logs: Workspace
    """`summary.md`, and each trial's `folder`, named `trial-1`, `trial-2` and so on. Pass it as `reading`."""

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


async def solve(
    ws: Workspace, solver: Agent | None, *, times: int, replacements: int = 0, allow_fewer: bool = False
) -> Trials:
    """Have `solver` try the task `times` times, each in a new sandbox. None runs the task's own solution instead.

    A solver never gets `solution/` or `tests/`. docs/settings.md says what a solver's settings mean.

    An invalid trial says nothing about the task, so up to `replacements` more trials replace invalid ones. If there
    are still fewer than `times` valid trials, raise `MinicombError`, or return what there is with `allow_fewer`.
    """
    name = solver.name if solver else "solution"
    return await _solve(ws, solver, name, times=times, replacements=replacements, allow_fewer=allow_fewer)


async def _solve(
    ws: Workspace, solver: Agent | None, name: str, *, times: int, replacements: int = 0, allow_fewer: bool = False
) -> Trials:
    """`name` is what the record calls the trials."""
    if solver and agent_settings(solver.name).pass_env:
        raise SettingsError(
            f"agent.{solver.name}: a solver cannot have `pass_env`, because Harbor makes its sandbox; name what Harbor "
            "needs in `pass_env` in [trials]"
        )
    if solver and agent_settings(solver.name).env:
        raise SettingsError(
            f"agent.{solver.name}: a solver cannot have `env`, because Harbor makes its sandbox; leave it out"
        )

    async def body(start: Start | None) -> _Ran:
        settings = agent_settings(solver.name) if solver else None
        emit("solve_started", agent=name, model=settings.model if settings else "")
        with at_work(settings):
            ran = await _run_trials(ws, solver, name, times, replacements)
            valid = _valid(ran)
            emit("solve_ended", agent=name, passed=sum(trial.passed for trial, _ in ran), valid=valid, trials=len(ran))
            if valid < times and not allow_fewer:
                errors = dict.fromkeys(_error(trial) for trial, _ in ran if not trial.valid)
                who = f"agent.{solver.name}" if solver else "the task's own solution"
                raise MinicombError(
                    f"only {valid} of {len(ran)} trials of {who} got a reward, and {times} have to. "
                    f"The others: {'; '.join(errors)}"
                )
        return ran

    arguments = {
        "solver": solver,
        "turn_timeout_s": agent_settings(solver.name).turn_timeout_s if solver else None,
        "times": times,
        "replacements": replacements,
        "allow_fewer": allow_fewer,
    }
    ran = await saved_call(
        "solve", ws, arguments, body, reuse=lambda ran: "always" if _valid(ran) >= times else "never"
    )
    logs = Workspace(new_folder())
    trials: list[Trial] = []
    for n, (trial, files) in enumerate(ran, 1):
        await in_thread(logs.copy, files.path, f"trial-{n}")
        trials.append(replace(trial, folder=logs.path / f"trial-{n}"))
    logs.write("summary.md", _summary(trials))
    return Trials(tuple(trials), logs)


type _Ran = Sequence[tuple[Trial, Workspace]]
"""Trials with the folders that Harbor made for them. Those stay in the record, so a saved call only points to them."""


def _valid(ran: _Ran) -> int:
    return sum(trial.valid for trial, _ in ran)


async def _run_trials(ws: Workspace, solver: Agent | None, name: str, times: int, replacements: int) -> _Ran:
    settings = agent_settings(solver.name) if solver else None
    endpoint = plugin("provider", settings.provider) if settings else None
    runner = plugin("trials")
    task = await in_thread(ws.fork)
    if solver:
        task.remove("solution/")

    async def run(count: int) -> Sequence[Trial]:
        # The runner may write into the task, so each run gets its own copy.
        copy = await in_thread(task.fork)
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
                    ran = await runner.run(copy.path, settings, endpoint, times=count, out=out, on_ended=on_ended)
                else:
                    ran = await runner.run(copy.path, settings, endpoint, times=count, out=out)
            spent = [trial.usage or Usage() for trial in ran]
            if settings and any(trial.valid for trial in ran):  # A reward says that the model answered to the end.
                answered(settings)
            return ran
        finally:
            if followed:
                emit("trials_ended", ended=0, trials=0)
            if settings:  # The task's own solution uses no model.
                for usage in spent:
                    emit_usage(settings, usage)

    trials: list[Trial] = []
    while count := min(times - sum(trial.valid for trial in trials), times + replacements - len(trials)):
        trials += await retrying(partial(run, count))
    # Harbor's errors name files in the folder where the trial ran, whose path differs each time.
    return [
        (replace(trial, error=trial.error and trial.error.replace(f"{trial.folder}/", "")), Workspace(trial.folder))
        for trial in trials
    ]


def _summary(trials: Sequence[Trial]) -> str:
    """How the trials ended, for an agent that will improve the task, and where to read more."""
    passes = sum(trial.passed for trial in trials)
    parts = [
        f"# {passes} of {len(trials)} trials passed",
        "Each trial has a folder here. `agent/` has what the solver did, `verifier/` what the tests printed, and "
        "`artifacts/` the files that were kept of its work. If the task has steps, look in `steps/`.",
    ]
    for trial in trials:
        if not trial.valid:
            outcome = f"It got no reward, so it says nothing about how hard the task is: {_error(trial)}"
        else:
            outcome = f"It {'passed' if trial.passed else 'failed'} with a reward of {trial.reward}."
        parts.append(f"## {trial.folder.name}\n\n{outcome}{_printed(trial)}")
    return "\n\n".join(parts) + "\n"


def _error(trial: Trial) -> str:
    return _end(trial.error or "the trial runner gave no reason")


def _end(text: str, limit: int = 3000) -> str:
    text = text.strip()
    return text if len(text) <= limit else f"[...]{text[-limit:]}"


_FILES = ("task.toml", "instruction.md", "environment/Dockerfile", "solution/solve.sh", "tests/test.sh")


@check
def valid(ws: Workspace) -> Iterator[str]:
    """The files of a task are there, no link leads out of it, and `task.toml` parses. With the `harbor` extra, Harbor
    also has to accept the task and know every key in `task.toml`."""
    missing = [name for name in _FILES if not ws.exists(name)]
    yield from (f"{name} is missing" for name in missing)
    links = _links_out(ws.path)
    yield from (f"{name} is a link that leads out of the task, so put what it leads to in its place" for name in links)
    if "instruction.md" not in missing and not ws.read("instruction.md").strip():
        yield "instruction.md is empty"
    if "task.toml" in missing:
        return
    try:
        config = tomllib.loads(ws.read("task.toml"))
    except tomllib.TOMLDecodeError as error:
        yield f"task.toml does not parse: {error}"
        return
    # An import could find a folder of tasks named `harbor` instead of the package.
    if any(distributions(name="harbor")):
        wrong = _wrong_settings(config)
        yield from wrong
        if not (missing or links or wrong):
            yield from _refused(ws)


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


def _refused(ws: Workspace) -> Iterator[str]:
    from harbor.models.task.task import Task

    try:
        Task(ws.path)
    except (OSError, ValueError, RuntimeError) as error:
        # The path of this private copy means nothing to an agent, and differs each time.
        folder = str(ws.path.resolve())
        yield f"Harbor does not accept the task: {error}".replace(f"{folder}/", "").replace(folder, ".")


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
    ws.write("solution/solve.sh", "#!/bin/sh\n")
    return await _has_to_fail(ws, "noop_fails", "A solution that does nothing")


def solution_fails(name: str, *, task: str = ".") -> Check:
    """As `noop_fails`, for a wrong solution you wrote. `name` is a file to use as `solve.sh`, or a folder to use as
    `solution/`, and `task` is the task's folder. Both are relative to the workspace."""
    return replace(_solution_fails.bind(name=name, task=task), name="solution_fails")


@check
async def _solution_fails(ws: Workspace, name: str, task: str) -> str | None:
    name = name.rstrip("/")
    solution = PurePosixPath(task, "solution").as_posix()
    if not ws.exists(f"{name}/"):
        ws.copy(name, f"{solution}/solve.sh")
    elif ws.exists(f"{name}/solve.sh"):
        ws.copy(name, solution)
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
    [trial] = (await _solve(ws, None, name, times=1, allow_fewer=True)).trials
    return trial, _printed(trial)


_MOST_FILES = 10


def _printed(trial: Trial) -> str:
    """Why a graded trial ended early, and the end of what the task's own solution and the tests wrote."""
    files = Workspace(trial.folder)
    printed = ""
    if trial.valid and files.exists("result.json"):
        result = files.json("result.json")
        for part in (result, *(result.get("step_results") or ())):
            if fault := part.get("exception_info"):
                printed += f"\n\nIt ended early: {fault['exception_type']}: {_end(fault['exception_message'])}"
    for who, *names in (("solution", "agent/oracle.txt"), ("tests", "verifier/test-stdout.txt", "verifier/*.log")):
        # If the task has steps, each has its own files. A link that leads out of the folder is not among them.
        found = files.files(*names, *(f"steps/*/{name}" for name in names))
        paths = sorted(found, key=lambda path: path.endswith(".log"))  # What was printed says the most.
        for path in paths[:_MOST_FILES]:
            text = files.read_bytes(path).decode(errors="replace")
            printed += f"\n\nThe end of {path}, from the {who}:\n{_end(text)}"
        if len(paths) > _MOST_FILES:
            printed += f"\n\n{len(paths) - _MOST_FILES} more files from the {who} are not shown."
    return printed
