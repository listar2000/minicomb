"""Checks and solver trials for Harbor tasks. Each works on a workspace that is a task; use `at` for a subfolder."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from minicomb.agent import Agent
from minicomb.checks import Check
from minicomb.protocols import Trial
from minicomb.workspace import Workspace


@dataclass(frozen=True)
class Trials:
    """A solver's trials at one task."""

    trials: Sequence[Trial]
    logs: Workspace
    """Each trial's `folder`, named `trial-1`, `trial-2` and so on. Pass it as `reading`."""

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
    raise NotImplementedError


def _missing(name: str) -> Check:
    raise NotImplementedError(name)


def __getattr__(name: str) -> Check:
    # Placeholders until the checks exist. Replace each with a module-level check that has this behaviour:
    # valid: `task.toml`, `instruction.md`, `environment/Dockerfile`, `solution/solve.sh` and `tests/test.sh` exist,
    #   and `task.toml` parses.
    # oracle_passes: the task's own solution earns the full reward. A trial without a reward is a problem, and the
    #   problem includes the end of the trial's log.
    # noop_fails: a solution that does nothing earns less. A trial without a reward is a problem here too, because
    #   tests have to grade wrong work rather than crash on it.
    if name in {"valid", "oracle_passes", "noop_fails"}:
        return _missing(name)
    raise AttributeError(name)


def solution_fails(name: str, *, task: str = ".") -> Check:
    """As `noop_fails`, for a wrong solution you wrote. `name` is a file to use as `solve.sh`, or a folder to use as
    `solution/`, and `task` is the task's folder. Both are relative to the workspace."""
    raise NotImplementedError
