"""Checks: code that decides whether a workspace is good enough."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import PurePosixPath
from typing import Any, Protocol, overload, runtime_checkable

from jsonschema.validators import validator_for

from minicomb.engine.codec import source_of
from minicomb.engine.context import emit, emit_commit, inside_check, is_in_check, retrying, saved_call
from minicomb.engine.line import branch, end, land, missing
from minicomb.errors import FileProblem, MinicombError, Reject, WorkspaceBusy
from minicomb.patterns import Patterns, below, checked, names_in
from minicomb.waiting import in_own_thread
from minicomb.workspace import Version, Workspace, all_awaited, awaited, waiting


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
    """Anything that can stand in `until`: a `Check` or a `Rubric`.

    It can also have the attributes `sees` and `writes`, which mean what they mean for `check`."""

    name: str

    async def judge(self, ws: Workspace) -> CheckResult:
        """Judge `ws`. Minicomb passes a private copy, of which only what `writes` covers is kept."""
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
        """All problems that the checks found, in order."""
        return tuple(problem for result in self.results for problem in result.problems)

    def as_json(self) -> dict[str, Any]:
        """The report as a JSON value: `passed`, and `results` with each check's fields. A result has `out_of` and
        `reasons` only if a judge gave points, and `note` only if it is not empty."""
        results = [
            {
                "name": result.name,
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
    sees: Patterns
    writes: Patterns
    _function: Callable[..., Any]
    _source: str
    _arguments: Mapping[str, Any] = field(default_factory=dict)
    _folder: str = "."
    _defaults: Mapping[str, Any] = field(default_factory=dict)
    """Those of the function's arguments. The source may have only the name of a value that has changed."""

    @property
    def __wrapped__(self) -> Callable[..., Any]:
        """The function, which `codec.decode` looks for because `@check` puts a `Check` under its name."""
        return self._function

    async def judge(self, ws: Workspace) -> CheckResult:
        """Run it. Minicomb calls this, and a pipeline uses `verify`."""
        problems: list[str] = []
        try:
            mine = ws.at(self._folder)
            with all_awaited():
                if _is_async(self._function):
                    found = self._function(mine, **self._arguments)
                    if inspect.isawaitable(found):
                        found = await found
                    if isinstance(found, AsyncIterable):
                        async for problem in found:
                            problems.append(problem)
                    else:
                        problems += _listed(found)
                else:
                    # A function that yields does its work while it is listed, so that is for the thread too. It adds to
                    # `problems` one by one, because those from before an error count.
                    beside = {
                        name: waiting(value) if isinstance(value, Version) else value
                        for name, value in self._arguments.items()
                    }
                    find = partial(self._function, waiting(mine), **beside)
                    await in_own_thread(lambda: problems.extend(_listed(find())))
        except* FileProblem as errors:  # Also those from a `TaskGroup` in the check.
            problems += _reasons(errors)
        if not all(map(str.strip, problems)):
            raise MinicombError(f"{self.name} gave an empty text as a problem; when it finds none, it returns None")
        prefix = "" if self._folder == "." else f"{self._folder}: "
        return CheckResult(self.name, not problems, tuple(prefix + problem for problem in problems))

    def at(self, folder: str) -> Check:
        """The same check for a subfolder, as in `until=[valid.at("task")]`. Each of its problems begins with the
        folder, so the agent looks in the right place."""
        outer = PurePosixPath(folder)
        if outer == PurePosixPath("."):
            return self
        sees, writes = below(str(outer), self.sees), below(str(outer), self.writes)
        return replace(self, sees=sees, writes=writes, _folder=str(outer / self._folder))

    def bind(self, **arguments: Any) -> Check:
        """The same check with some of the function's keyword arguments set. Raise `TypeError` for an unknown one.

        Short texts and numbers among them are in its name, as in `tests_pass(parser)`.

        ```python
        until = [has_images.bind(minimum=3)]
        ```
        """
        inspect.signature(self._function).bind_partial(None, **arguments)
        arguments = {**self._arguments, **arguments}
        told = [str(value) for value in arguments.values() if isinstance(value, str | int)]
        short = ", ".join(value for value in told if len(value) <= _LONGEST_NAMED and value.isprintable())
        name = self.name.partition("(")[0]
        return replace(self, name=f"{name}({short})" if short else name, _arguments=arguments)


_LONGEST_NAMED = 40
"""How many characters an argument may have that the name of a check shows."""


def _is_async(function: Callable[..., Any]) -> bool:
    function = inspect.unwrap(function)  # A plain function may wrap an async one.
    return inspect.iscoroutinefunction(function) or inspect.isasyncgenfunction(function)


def _listed(found: Any) -> Iterable[str]:
    return () if found is None else [found] if isinstance(found, str) else found


def _reasons(errors: ExceptionGroup[FileProblem]) -> list[str]:
    reasons: list[str] = []
    for error in errors.exceptions:
        reasons += _reasons(error) if isinstance(error, ExceptionGroup) else [error.reason]
    return reasons


@overload
def check(function: Callable[..., Any], /) -> Check: ...
@overload
def check(
    *, sees: str | Sequence[str] | None = None, writes: str | Sequence[str] = ()
) -> Callable[[Callable[..., Any]], Check]: ...
def check(function=None, /, *, sees=None, writes=()):
    """Turn a function into a `Check`.

    The function takes a workspace and yields one string for each problem. It may return one string, a list or None
    instead. With `async def`, it awaits the workspace's methods. With `def`, it runs in a thread, and the methods wait
    by themselves, so leave the parameter without a type: `Workspace` would tell a type checker to expect `await`.

    A `FileProblem` it raises is one more problem, and after a `TransientError` the whole check runs again. Any other
    error is the check's own fault, so the item fails instead of sending the error to the agent.

    A problem names a file as the check does. So to check a subfolder, use `at` on the check and not on its workspace:
    then each problem begins with the folder, and the agent looks in the right one.

    A check works on a private copy. `writes` are patterns for files that it leaves as evidence: those it changed, added
    or removed are changed in the workspace too, whether or not it passed, so the agent and later checks see them.
    `sees` are patterns for the only files that the copy has besides those. A saved loop or `verify` is reused when
    nothing changed that its checks see, so say it for a check in a loop that runs beside others. With `sees`, a check
    that asks for another file that is there raises an error.

    ```python
    @check(writes="logs/")
    def builds(ws):
        ran = ws.run("make -C site", timeout_s=300)
        ws.write("logs/make.log", ran.stdout + ran.stderr)
        if ran.exit_code:
            yield "make failed in site/; read logs/make.log"
    ```
    """

    def make(function: Callable[..., Any], /) -> Check:
        name = getattr(function, "__name__", None)
        if name is None or isinstance(function, partial):
            raise TypeError(
                f"a check has to be a function made with `def` or `async def`, and {function} is not. To set some of "
                "its arguments, use `bind` on the check."
            )
        arguments = inspect.signature(function).parameters.items()
        defaults = {name: each.default for name, each in arguments if each.default is not each.empty}
        return Check(name, checked(sees), checked(writes), function, source_of(function), _defaults=defaults)

    return make(function) if function else make


@awaited
async def verify(ws: Workspace, checks: Checks) -> Report:
    """Run checks once, outside a loop, and report. It raises nothing for a problem; see `Report.require`.

    If a check raises an error or `Reject`, but not `FileProblem`, so does this, and `ws` stays as it was, without any
    evidence.

    ```python
    (await verify(ws, [answers_agree])).require()
    ```
    """
    require_checks(checks)
    return await saved_call(
        "verify",
        ws,
        {"checks": checks},
        lambda mine, _: run_checks(mine, checks),
        sees=seen_by(checks),
        writes=written_by(checks),
        reuse=lambda report: "always" if report.passed else "until_again",
    )


def require_checks(checks: Checks) -> None:
    """Raise `TypeError` for anything that is not a list of checks, such as one with a function that lacks `@check`."""
    if isinstance(checks, Checker):
        raise TypeError(f"checks have to be in a list, so write `[{checks.name}]`")
    for checker in _each(checks):
        if isinstance(checker, list):
            raise TypeError("checks that run at the same time have to be in a tuple, and not in a list")
        if not isinstance(checker, Checker):
            name = getattr(checker, "__name__", repr(checker))
            raise TypeError(f"{name} is not a check. A function needs `@check` above it.")


def seen_by(checks: Checks) -> list[Patterns]:
    """What each check sees, and so what its result depends on."""
    return [patterns for checker in _each(checks) for patterns in (_sees(checker), _writes(checker))]


def written_by(checks: Checks) -> list[Patterns]:
    return [_writes(checker) for checker in _each(checks)]


def _each(checks: Checks) -> list[Checker]:
    return [checker for entry in checks for checker in (entry if isinstance(entry, tuple) else (entry,))]


def _sees(checker: Checker) -> Patterns:
    return checked(getattr(checker, "sees", None))


def _writes(checker: Checker) -> Patterns:
    return checked(getattr(checker, "writes", ()))


async def run_checks(ws: Workspace, checks: Checks, *, writes: Patterns = ()) -> Report:
    """Run `checks` on `ws`, and leave their evidence there.

    Each plain name in `writes` has to exist, or no check runs. If there is one, the report begins with a result about
    them, which is not one of the pipeline's checks."""
    shown = not is_in_check()  # What a check finds with a `verify` of its own is not what the loop's checks found.
    if shown:
        emit("checks_started")
    report = Report(())
    if names_in(writes):
        problems = tuple(f"there is no {name}" for name in await missing(ws, writes))
        report = Report((CheckResult("writes", not problems, problems),))
    for entry in checks:
        group = entry if isinstance(entry, tuple) else (entry,)
        if report.passed:
            start = ws.version
            async with asyncio.TaskGroup() as tasks:
                judging = [tasks.create_task(_judge(checker, start, ws)) for checker in group]
            results = [task.result() for task in judging]
        else:
            results = [CheckResult(checker.name, None) for checker in group]
        report = Report((*report.results, *results))
    if shown:
        emit("checks_ended", problems=list(report.problems), **report.as_json())
    return report


async def _judge(checker: Checker, start: Version, ws: Workspace) -> CheckResult:
    """Run one check on a private copy of `start`, from which all checks of a group start, and land its evidence."""

    async def once() -> CheckResult:
        mine = await branch(start, sees=_sees(checker), writes=_writes(checker))
        try:
            async with inside_check():
                result = await checker.judge(mine)
        except FileProblem as problem:
            result = CheckResult(checker.name, False, (problem.reason,))
        finally:
            await end(mine)
        try:
            landed = await land(mine, ws, only=_writes(checker))
        except WorkspaceBusy as error:
            raise WorkspaceBusy(f"{checker.name} and another check of its group wrote one file: {error}") from error
        if landed.changed.count:
            emit_commit(landed)
        return result

    return await retrying(once)


def json_matches(name: str, schema: Mapping[str, Any]) -> Check:
    """A check that a file is JSON that matches a JSON Schema, with one problem for each mismatch. Of a long value, the
    problem has the start and the length."""
    validator_for(schema).check_schema(dict(schema))
    return replace(_json_matches.bind(name=name, schema=schema), name=f"json_matches({name})", sees=checked(name))


@check
def _json_matches(ws: Any, name: str, schema: Mapping[str, Any]) -> Iterable[str]:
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
