"""Checks: code that decides whether a workspace is good enough."""

from __future__ import annotations

import asyncio
import inspect
import shutil
from collections.abc import AsyncIterable, Callable, Coroutine, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import PurePosixPath
from typing import Any, Protocol, overload, runtime_checkable

from jsonschema.validators import validator_for

from minicomb._codec import fingerprint, source_of
from minicomb._context import changing, emit, inside_check, retrying, saved_call
from minicomb.errors import FileProblem, Reject
from minicomb.sandbox import to_the_end
from minicomb.workspace import Workspace, copies, new_folder, patterns_of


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
        results = [
            {
                "name": result.name,
                "passed": result.passed,
                "problems": list(result.problems),
                "scores": None if result.scores is None else dict(result.scores),
            }
            for result in self.results
        ]
        return {"passed": self.passed, "results": results}

    def require(self) -> None:
        """Raise `Reject` with the problems unless the report passed."""
        if not self.passed:
            names = [result.name for result in self.results if result.passed is False]
            raise Reject(f"{', '.join(names)} did not pass", problems=self.problems)


@dataclass(eq=False)
class Check:
    """A check made from a function by `check`."""

    # A saved call depends on every field, so all that a check depends on has to be in one.
    name: str
    keeps: tuple[str, ...]
    _function: Callable[..., Any]
    _source: str
    _arguments: Mapping[str, Any] = field(default_factory=dict)
    _folder: str = "."

    @property
    def __wrapped__(self) -> Callable[..., Any]:
        """The function, which `_codec.decode` looks for because `@check` puts a `Check` under its name."""
        return self._function

    async def judge(self, ws: Workspace) -> CheckResult:
        problems: list[str] = []
        try:
            find = partial(self._function, ws.at(self._folder), **self._arguments)
            is_async = inspect.iscoroutinefunction(find) or inspect.isasyncgenfunction(find)
            found = find() if is_async else await asyncio.to_thread(find)
            if inspect.isawaitable(found):  # Also when a plain function wraps an async one.
                found = await found
            if isinstance(found, AsyncIterable):
                async for problem in found:
                    problems.append(problem)
            elif found is not None:
                # A function that yields does its work here, so this needs a thread too.
                await asyncio.to_thread(problems.extend, [found] if isinstance(found, str) else found)
        except FileProblem as problem:
            problems.append(problem.reason)
        prefix = "" if self._folder == "." else f"{self._folder}: "
        return CheckResult(self.name, not problems, tuple(prefix + problem for problem in problems))

    def at(self, folder: str) -> Check:
        outer = PurePosixPath(folder)
        if outer == PurePosixPath("."):
            return self
        keeps = tuple(f"{outer}/{pattern}" for pattern in self.keeps)
        return replace(self, keeps=keeps, _folder=str(outer / self._folder))

    def bind(self, **arguments: Any) -> Check:
        """The same check with some of the function's keyword arguments set. Raise `TypeError` for an unknown one."""
        inspect.signature(self._function).bind_partial(None, **arguments)
        return replace(self, _arguments={**self._arguments, **arguments})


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

    def make(function: Callable[..., Any]) -> Check:
        return Check(function.__name__, patterns_of(keeps), function, source_of(function))

    return make(function) if function else make


async def verify(ws: Workspace, checks: Checks) -> Report:
    """Run checks once, outside a loop, and report. It raises nothing for a problem; see `Report.require`.

    If a check raises an error or `Reject`, so does this, and `ws` stays as it was, without any evidence.
    """
    with changing(ws):
        return await saved_call(
            "verify",
            ws,
            {"checks": checks},
            lambda _: _run(ws, checks),
            reuse=lambda report: "always" if report.passed else "until_again",
        )


type _Evidence = tuple[Workspace, set[str]]
"""The private copy of a check, and the names of the files in `keeps` that it changed, added or removed there."""


async def _run(ws: Workspace, checks: Checks) -> Report:
    # The private copies of the checks go in one folder, and so does what a check forks itself. After an error it stays
    # until the item ends, because a `Reject` may point to a copy in it.
    folder = new_folder()
    outer = copies.set(folder)
    try:
        report, evidence = await _run_groups(ws, checks)
    finally:
        copies.reset(outer)
    emit("checks_ended", passed=report.passed, problems=list(report.problems))

    def bring_back() -> None:
        _add(evidence, ws)
        shutil.rmtree(folder, ignore_errors=True)

    # A thread cannot be stopped, so it must not go on changing `ws` after this call has ended.
    await to_the_end(asyncio.to_thread(bring_back))
    return report


async def _run_groups(ws: Workspace, checks: Checks) -> tuple[Report, Sequence[_Evidence]]:
    report = Report(())
    evidence: list[_Evidence] = []
    for entry in checks:
        group = entry if isinstance(entry, tuple) else (entry,)
        if report.passed:
            judged = await _together(_judge(checker, ws, evidence) for checker in group)
            results = [result for result, _ in judged]
            evidence += [kept for _, kept in judged]
        else:
            results = [CheckResult(checker.name, None) for checker in group]
        report = Report((*report.results, *results))
    return report, evidence


async def _judge(checker: Checker, ws: Workspace, evidence: Sequence[_Evidence]) -> tuple[CheckResult, _Evidence]:
    """Run one check on a private copy of `ws` with the evidence of the entries before it."""
    keeps = patterns_of(getattr(checker, "keeps", ()))

    def hashes(copy: Workspace) -> dict[str, str]:
        return copy.hashes(*keeps) if keeps else {}  # No pattern would mean every file.

    def prepare() -> tuple[Workspace, dict[str, str]]:
        copy = ws.fork()
        _add(evidence, copy)
        return copy, hashes(copy)

    async def once() -> tuple[CheckResult, _Evidence]:
        copy, before = await asyncio.to_thread(prepare)
        async with inside_check():
            try:
                result = await checker.judge(copy)
            except FileProblem as problem:
                result = CheckResult(checker.name, False, (problem.reason,))
        after = await asyncio.to_thread(hashes, copy)
        return result, (copy, {name for name, _ in before.items() ^ after.items()})

    return await retrying(once)


def _add(evidence: Iterable[_Evidence], ws: Workspace) -> None:
    for copy, names in evidence:
        if names:  # No pattern would mean every file.
            ws.adopt(copy, *names)


async def _together[T](coroutines: Iterable[Coroutine[Any, Any, T]]) -> list[T]:
    """Await them all at the same time. An error cancels the others and is raised as it is, not in a group."""
    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(coroutine) for coroutine in coroutines]
    except ExceptionGroup as errors:
        first = errors.exceptions[0]
    else:
        return [task.result() for task in tasks]
    raise first  # Out here, so that it keeps its own cause and context.


def unchanged(ws: Workspace, *patterns: str) -> Check:
    """A check that the matching files are still as they are in `ws` now: none changed, added or removed."""
    return replace(_unchanged.bind(patterns=patterns, before=_state(ws, patterns)), name="unchanged")


@check
def _unchanged(ws: Workspace, patterns: Sequence[str], before: Mapping[str, Sequence[str]]) -> Iterable[str]:
    now = _state(ws, patterns)
    for name in sorted(before.keys() | now.keys()):
        if name not in now:
            yield f"{name} was removed, but it has to stay as it was"
        elif name not in before:
            yield f"{name} was added, but nothing may be added there"
        elif now[name] != before[name]:
            yield f"{name} was changed, but its content and its mode have to stay as they were"


def _state(ws: Workspace, patterns: Sequence[str]) -> dict[str, Sequence[str]]:
    """All that can change about each file that matches. The fingerprint of a link says where it leads, not what is
    there, and a file in a folder behind a link has none."""
    fingerprints = fingerprint(ws)
    return {name: [digest, fingerprints.get(name, "")] for name, digest in ws.hashes(*patterns).items()}


def json_matches(name: str, schema: Mapping[str, Any]) -> Check:
    """A check that a file is JSON that matches a JSON Schema, with one problem for each mismatch."""
    validator_for(schema).check_schema(dict(schema))
    return replace(_json_matches.bind(name=name, schema=schema), name="json_matches")


@check
def _json_matches(ws: Workspace, name: str, schema: Mapping[str, Any]) -> Iterable[str]:
    for error in validator_for(schema)(schema).iter_errors(ws.json(name)):
        yield f"{name} at {error.json_path}: {error.message}"
