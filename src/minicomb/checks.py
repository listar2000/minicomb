"""Checks: code that decides whether a workspace is good enough."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, overload, runtime_checkable

from minicomb.workspace import Workspace


@dataclass(frozen=True)
class CheckResult:
    """What one check found. `passed` is None when an earlier group failed first, so the check never ran."""

    name: str
    passed: bool | None
    problems: tuple[str, ...] = ()
    scores: Mapping[str, int] | None = None
    """A rubric's points for each criterion."""


@runtime_checkable
class Checker(Protocol):
    """Anything that can stand in `until`: a `Check` or a `Rubric`."""

    name: str

    async def judge(self, ws: Workspace) -> CheckResult:
        """Judge `ws`. Minicomb passes a private copy, so nothing written to it is kept unless the check
        declares `keeps`."""
        ...

    def at(self, folder: str) -> Checker:
        """The same check, given `folder` as its workspace. Each of its problems starts with `<folder>: `."""
        ...


type Checks = Sequence[Checker | tuple[Checker, ...]]
"""Checks in order. A tuple is a group that runs at the same time. The first group with a problem ends the list."""


@dataclass(frozen=True)
class Report:
    """The results of a list of checks, in order."""

    results: tuple[CheckResult, ...]

    @property
    def passed(self) -> bool:
        """Whether every check ran and passed."""
        return all(result.passed is True for result in self.results)

    @property
    def problems(self) -> tuple[str, ...]:
        return tuple(problem for result in self.results for problem in result.problems)

    def as_json(self) -> dict[str, Any]:
        """The report as a JSON value: `passed`, and `results` with each check's fields."""
        raise NotImplementedError

    def require(self) -> None:
        """Raise `Reject` with the problems unless the report passed."""
        raise NotImplementedError


class Check:
    """A check made from a function by `check`."""

    name: str
    keeps: tuple[str, ...]

    async def judge(self, ws: Workspace) -> CheckResult:
        raise NotImplementedError

    def at(self, folder: str) -> Check:
        raise NotImplementedError

    def bind(self, **arguments: Any) -> Check:
        """The same check with some of the function's keyword arguments set. Raise `TypeError` for an unknown one."""
        raise NotImplementedError


@overload
def check(function: Callable[..., Any], /) -> Check: ...
@overload
def check(*, keeps: str | Sequence[str] = ()) -> Callable[[Callable[..., Any]], Check]: ...
def check(function=None, /, *, keeps=()):
    """Turn a function into a `Check`.

    The function takes a workspace and yields one string for each problem. It may be async, and it may return one
    string, a list or None instead of yielding. One that is not async runs in a thread. A `FileProblem` it raises is
    one more problem, and after a `TransientError` the whole check runs again. Any other error is the check's own
    fault, so the item fails instead of sending the error to the agent.

    `keeps` are patterns for files the check writes as evidence. When its group ends, those it changed, added or
    removed are changed in the workspace too, whether or not it passed. The agent and later checks then see them.
    """
    raise NotImplementedError


async def verify(ws: Workspace, checks: Checks) -> Report:
    """Run checks once, outside a loop, and report. It raises nothing for a problem; see `Report.require`."""
    raise NotImplementedError


def unchanged(ws: Workspace, *patterns: str) -> Check:
    """A check that the matching files are still as they are in `ws` now: none changed, added or removed."""
    raise NotImplementedError


def json_matches(name: str, schema: Mapping[str, Any]) -> Check:
    """A check that a file is JSON that matches a JSON Schema, with one problem for each mismatch."""
    raise NotImplementedError
