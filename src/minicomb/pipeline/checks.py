"""Checks: code that decides whether a workspace is good enough."""

from __future__ import annotations

import asyncio
import inspect
import os
from collections.abc import AsyncIterable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import PurePosixPath
from typing import Any, Protocol, overload, runtime_checkable

from jsonschema.validators import validator_for

from minicomb.engine.codec import source_of
from minicomb.engine.context import changing, emit, in_thread, inside_check, is_in_check, retrying, saved_call
from minicomb.errors import FileProblem, Reject
from minicomb.workspace import Workspace, patterns_of


@dataclass(frozen=True)
class CheckResult:
    """What one check found. `passed` is None when an earlier group failed first, so the check never ran.

    Minicomb saves it in the record, so a check of your own has to give `scores` and `reasons` as plain dictionaries."""

    name: str
    passed: bool | None
    problems: tuple[str, ...] = ()
    scores: Mapping[str, int] | None = None
    """A rubric's points for each criterion."""
    reasons: Mapping[str, str] | None = None
    """Why its judge gave these points, for each criterion, also when the rubric passed."""
    note: str = ""
    """What an agent should know besides the problems. A loop puts it after them in its next message. A rubric that
    failed says how many points it gives and needs, and what is good already."""
    out_of: int | None = None
    """The most points that one criterion can get."""


@runtime_checkable
class Checker(Protocol):
    """Anything that can stand in `until`: a `Check` or a `Rubric`."""

    name: str

    async def judge(self, ws: Workspace) -> CheckResult:
        """Judge `ws`. Minicomb passes a private copy, so nothing written to it is kept unless the check
        declares `keeps`."""
        ...

    def at(self, folder: str) -> Checker:
        """The same check, given `folder` as its workspace. Each of its problems starts with `<folder>: `, and so does
        its `note`."""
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
        """The report as a JSON value: `passed`, and `results` with each check's fields. A result has `out_of` and
        `reasons` only if a judge gave points, and `note` only if it is not empty."""
        results = [
            {
                "name": "made" if result.name == "_made" else result.name,  # The check for a loop's `makes`.
                "passed": result.passed,
                "problems": list(result.problems),
                "scores": None if result.scores is None else dict(result.scores),
            }
            | ({} if result.out_of is None else {"out_of": result.out_of})
            | ({} if result.reasons is None else {"reasons": dict(result.reasons)})
            | ({"note": result.note} if result.note else {})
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
        """The function, which `codec.decode` looks for because `@check` puts a `Check` under its name."""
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
        except* FileProblem as errors:  # Also those from a `TaskGroup` in the check.
            problems += _reasons(errors)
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


def _reasons(errors: ExceptionGroup[FileProblem]) -> list[str]:
    reasons: list[str] = []
    for error in errors.exceptions:
        reasons += _reasons(error) if isinstance(error, ExceptionGroup) else [error.reason]
    return reasons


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

    def make(function: Callable[..., Any], /) -> Check:
        name = getattr(function, "__name__", None)
        if name is None or isinstance(function, partial):
            raise TypeError(
                f"a check has to be a function made with `def` or `async def`, and {function} is not. To set some of "
                "its arguments, use `bind` on the check."
            )
        return Check(name, patterns_of(keeps), function, source_of(function))

    return make(function) if function else make


async def verify(ws: Workspace, checks: Checks) -> Report:
    """Run checks once, outside a loop, and report. It raises nothing for a problem; see `Report.require`.

    If a check raises an error or `Reject`, so does this, and `ws` stays as it was, without any evidence.
    """
    require_checks(checks)
    with changing(ws):
        return await saved_call(
            "verify",
            ws,
            {"checks": checks},
            lambda _: _run(ws, checks),
            reuse=lambda report: "always" if report.passed else "until_again",
        )


def require_checks(checks: Checks) -> None:
    """Raise `TypeError` for anything that is not a check, such as a function whose author forgot `@check`."""
    for entry in checks:
        for checker in entry if isinstance(entry, tuple) else (entry,):
            if not isinstance(checker, Checker):
                name = getattr(checker, "__name__", repr(checker))
                raise TypeError(f"{name} is not a check. A function needs `@check` above it.")


type _Evidence = tuple[Workspace, set[str]]
"""The private copy of a check, and the names of the files in `keeps` that it changed, added or removed there."""


async def _run(ws: Workspace, checks: Checks) -> Report:
    shown = not is_in_check()  # What a check finds with a `verify` of its own is not what the loop's checks found.
    if shown:
        emit("checks_started")
    report = Report(())
    evidence: list[_Evidence] = []
    for entry in checks:
        group = entry if isinstance(entry, tuple) else (entry,)
        if report.passed:
            async with asyncio.TaskGroup() as tasks:
                judging = [tasks.create_task(_judge(checker, ws, evidence)) for checker in group]
            judged = [task.result() for task in judging]
            results = [result for result, _ in judged]
            evidence += [kept for _, kept in judged]
        else:
            results = [CheckResult(checker.name, None) for checker in group]
        report = Report((*report.results, *results))
    if shown:
        emit("checks_ended", problems=list(report.problems), **report.as_json())
    await in_thread(_add, evidence, ws)
    return report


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
        copy, before = await in_thread(prepare)
        try:
            async with inside_check():
                result = await checker.judge(copy)
        except FileProblem as problem:
            result = CheckResult(checker.name, False, (problem.reason,))
        after = await in_thread(hashes, copy)
        return result, (copy, {name for name, _ in before.items() ^ after.items()})

    return await retrying(once)


def _add(evidence: Iterable[_Evidence], ws: Workspace) -> None:
    for copy, names in evidence:
        if names:  # No pattern would mean every file.
            ws.adopt(copy, *names)


def unchanged(ws: Workspace, *patterns: str) -> Check:
    """A check that the matching files are still as they are in `ws` now: none changed, added or removed."""
    return replace(_unchanged.bind(patterns=patterns, before=_state(ws, patterns)), name="unchanged")


@check
def _unchanged(ws: Workspace, patterns: Sequence[str], before: Mapping[str, Sequence[Any]]) -> Iterable[str]:
    now = _state(ws, patterns)
    for name in sorted(before.keys() | now.keys()):
        if name not in now:
            yield f"{name} was removed, but it has to stay as it was"
        elif name not in before:
            yield f"{name} was added, but nothing may be added there"
        elif now[name] != before[name]:
            yield f"{name} was changed, but its content and its mode have to stay as they were"


def _state(ws: Workspace, patterns: Sequence[str]) -> dict[str, Sequence[Any]]:
    """The content of each file that matches, whether it is executable, and where it leads if it is a link."""
    state = {}
    for name, content in ws.hashes(*patterns).items():
        path = ws.path / name
        executable = bool(path.stat().st_mode & 0o111)
        state[name] = [content, executable, os.readlink(path) if path.is_symlink() else None]
    return state


def json_matches(name: str, schema: Mapping[str, Any]) -> Check:
    """A check that a file is JSON that matches a JSON Schema, with one problem for each mismatch. Of a long value, the
    problem has the start and the length."""
    validator_for(schema).check_schema(dict(schema))
    return replace(_json_matches.bind(name=name, schema=schema), name="json_matches")


@check
def _json_matches(ws: Workspace, name: str, schema: Mapping[str, Any]) -> Iterable[str]:
    for mismatch in mismatches(ws.json(name), schema):
        yield f"{name} at {mismatch}"


_LONGEST_VALUE = 200
_LONGEST_MISMATCH = 1_200
"""In characters. The second is higher, so that an agent sees every value that an ordinary `enum` allows."""


def mismatches(value: Any, schema: Mapping[str, Any]) -> Iterable[str]:
    """Where a JSON value does not match a schema, and why, for the model that wrote it.

    What `jsonschema` says of a mismatch can repeat the whole value. Of a long one only the start is kept, and its
    length and the rule that it breaks are added, whatever rule that is.
    """
    for error in validator_for(schema)(schema).iter_errors(value):
        told, wrong = error.message, repr(error.instance)
        if len(wrong) > _LONGEST_VALUE and wrong in told:
            sized = isinstance(error.instance, str | list | dict)
            length = f"the value has length {len(error.instance)}, and " if sized else ""
            rule = f"{error.validator}: {error.validator_value!r}" if error.validator else "False"
            told = f"{told.replace(wrong, wrong[:_LONGEST_VALUE] + '…')} ({length}the schema says {rule})"
        if len(told) > _LONGEST_MISMATCH:  # A long rule, or many names. The end can say what is wrong with them.
            told = f"{told[: _LONGEST_MISMATCH - 100]}…{told[-100:]}"
        yield f"{error.json_path}: {told}"
