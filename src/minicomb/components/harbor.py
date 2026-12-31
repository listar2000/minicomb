"""Check a Harbor task, explain failed trials and revise the task."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from inspect import iscoroutine
from pathlib import PurePosixPath

from minicomb import Agent, Check, MinicombError, Reject, Version, Workspace, json_matches
from minicomb.harbor import Trials, noop_fails, oracle_passes, solution_fails, solve, valid

__all__ = ["CAUSES", "QUESTION", "Round", "explain_failures", "hard_but_fair", "harden", "proven", "what_was_wrong"]


def proven(task: str = ".", *, wrong: str | Sequence[str] = ()) -> list[Check | tuple[Check, ...]]:
    """Return checks for the task in `task`. After `valid` passes, the solution trials run at the same time.

    The task's solution has to pass. Doing nothing and each solution in `wrong` have to fail. Give one name or
    several, each a script or a solution folder relative to the workspace. Missing files raise no error here.
    The checks report problems when you pass the list to `verify` or `until`.
    """
    names = (wrong,) if isinstance(wrong, str) else wrong
    return [
        valid.at(task),
        (oracle_passes.at(task), noop_fails.at(task), *(solution_fails(name, task=task) for name in names)),
    ]


QUESTION: str = """\
Why did each trial fail? Judge each trial on its own, from its files and the task.
Draw no conclusions from how many trials failed.

The solver saw `instruction.md` and could explore the machine built from `environment/`. It never saw `solution/`
or `tests/`. In each trial, read what the tests printed in `verifier/` and what the solver did in `agent/`. For a task
with steps, look under `steps/<name>/`.

Compare what the solver did with what each failed test demands. Where could a careful solver have learned about that
requirement? Don't blame the task if reading the instruction or looking around the machine would have settled it.
Check whether the machine worked as promised and whether the test would reject work that is right on a fair reading
of the instruction. The task's own solution knows the tests. A test can be wrong even if that solution passes it."""
"""What `explain_failures` asks if you give it no `question`."""

CAUSES: Mapping[str, str] = {
    "work": "The solver could have known what was asked, but got it wrong or did not finish.",
    "task": (
        "The instruction, the environment or the tests are at fault. "
        "Work that is right on a fair reading of the instruction would fail too."
    ),
}
"""What the default causes `work` and `task` mean in `explain_failures`."""


def _failed(trials: Trials) -> list[str]:
    return [trial.folder.name for trial in trials.trials if trial.valid and not trial.passed]


async def explain_failures(
    ws: Workspace,
    trials: Trials,
    judge: Agent,
    *,
    question: str = QUESTION,
    causes: Mapping[str, str] = CAUSES,
    task: str = "task",
) -> dict[str, dict[str, str]]:
    """Ask `judge` to explain the failed trials from `solve`. Skip trials that got no reward.

    The judge sees only the task in `task` and the failed trials' folders in `trials.logs`. Use `task="."` if the
    workspace is the task. The judge works on a fork of `ws`. After `question` it gets the names and meanings in
    `causes`, the trials and how to answer.

    Return a `cause` and a `why` for each trial by folder name. A `why` can give the solution away. It is for the
    author, never for a solver. With no failures, return `{}` without starting the judge. Raise `Reject` if the
    judge's last attempt still has problems.
    """
    failed = _failed(trials)
    if not failed:
        return {}

    choices = "\n".join(f"- {name}: {meaning}" for name, meaning in causes.items())
    form = {name: {"cause": "...", "why": "..."} for name in failed}
    prompt = f"""\
{question}

{choices}

The task is in `{task}`. Write `failures.json` in this form, with one entry for each trial under `/reading`.
For `cause`, choose one name from the list above. In `why`, explain in one or two sentences and name the test or
quote the sentence that decides it. If anything in the instruction speaks against your verdict, quote it too
and say why you reached that verdict anyway.

{json.dumps(form)}"""

    explanation = {
        "type": "object",
        "properties": {"cause": {"enum": list(causes)}, "why": {"type": "string", "pattern": r"\S"}},
        "required": ["cause", "why"],
        "additionalProperties": False,
    }
    schema = {
        "type": "object",
        "properties": dict.fromkeys(failed, explanation),
        "required": failed,
        "additionalProperties": False,
    }
    fork = ws.fork()
    await fork.remove("failures.json")
    await judge.work(
        fork,
        prompt,
        sees=None if PurePosixPath(task) == PurePosixPath(".") else task,
        writes="failures.json",
        reading={name: trials.logs.at(name) for name in failed},
        until=[json_matches("failures.json", schema)],
    )
    return await fork.json("failures.json")


@dataclass(frozen=True)
class Round:
    """One round of `harden`, numbered from 1 to `of`. Follow `before` to see the earlier rounds.

    A step that takes a round runs again on resuming if you change `rounds`, because `of` is another then.
    """

    number: int
    of: int
    task: Version
    """The whole workspace as the solver tried it, before the judge could change it."""
    before: Round | None
    trials: Trials
    why: dict[str, dict[str, str]] | None = None
    """The judge's answer as in `explain_failures`. Empty if nothing failed, None without a judge or while it works."""

    @property
    def is_last(self) -> bool:
        """Whether no other round follows, whatever `until` says."""
        return self.number == self.of


def hard_but_fair(now: Round) -> bool:
    """Some valid trials passed and some failed. The judge explained every failure and blamed none on the task.

    Only the cause `task` counts as a fault of the task. If your judge has `causes` of its own, keep that name for
    every such fault, or give `harden` your own `until` and `remind`. Otherwise it accepts a task that the judge found
    unfair.
    """
    why = now.why or {}
    return (
        0 < now.trials.passes < now.trials.valid
        and all(name in why for name in _failed(now.trials))
        and all(reason["cause"] != "task" for reason in why.values())
    )


def what_was_wrong(now: Round) -> str:
    """Tell the author what to repair, or how to change the difficulty if the task needs no repair.

    As in `hard_but_fair`, only failures with the cause `task` are faults to repair. Without any, a mixed result counts
    as too easy, so a rule with a lower limit needs a `remind` of its own.
    """
    faults = [f"- {name}: {reason['why']}" for name, reason in (now.why or {}).items() if reason["cause"] == "task"]
    if faults:
        return """\
In these trials, work that is right on a fair reading of the instruction would fail. Repair each fault where it
lies, in the instruction, the environment or the tests. Check that a different correct solution would pass too.
Keep the work as hard as it is. Say what the result must be. Let the solver work out how to get there.

""" + "\n".join(faults)
    if now.trials.passes:
        return f"""\
{now.trials.passes} of {now.trials.valid} valid trials passed. That is too easy. Read the successful trials.
What let the solver through? Take away the shortcut. If a simple approach really does solve the task, find a
case that matters and that this approach would miss. Make the work itself harder. Keep every requirement clear.
Leave the solution out of the instruction."""
    return """\
No trial passed. Find where the solver got stuck. Make that part easier, for example by giving the solver
a better starting point. Keep the instruction as clear as it is."""


async def harden(
    ws: Workspace,
    solver: Agent | Callable[[Workspace], Awaitable[Trials]],
    revise: Callable[[Workspace, str, Round], Awaitable[object]] | None,
    *,
    judge: Agent | Callable[[Workspace, Round], Awaitable[dict[str, dict[str, str]]]] | None = None,
    until: Callable[[Round], bool] = hard_but_fair,
    remind: Callable[[Round], str] = what_was_wrong,
    otherwise: Callable[[Round], Round] | None = None,
    times: int = 4,
    rounds: int = 3,
    task: str = "task",
) -> Round:
    """Try a task and revise it until `until(now)` holds. Return that round and copy only its `task` folder into `ws`.

    All rounds share one fork of `ws`. For an agent, `times` sets the number of trials and allows as many
    replacements. A function `solver(fork)` chooses that number itself and must leave the task it tried in place.
    If it returns no valid trials, raise `MinicombError`.

    With an agent as `judge`, `harden` calls `explain_failures`. A function `judge(fork, now)` runs even when all
    trials passed and may revise the task itself. In that case pass None for `revise`. Otherwise, between rounds,
    `revise(fork, remind(now), now)` prepares the next task. Without a judge, give your own `until`.

    Raise `ValueError` before the first trial if `rounds` is less than 1, or if an agent as solver has `times` below 1,
    or below 2 with `hard_but_fair`. The same goes for `hard_but_fair` without a judge, and for more than one round when
    `revise` is None and `judge` is not a function.

    `until(now)` must return a bool or the call raises `TypeError`. Call `otherwise(now)` only if `until` returns
    False on the last round. It chooses that round or an earlier one. Without it, raise `Reject` with the last
    reminder and the version that was tried. If anything raises, `ws` stays as it was.
    """
    if rounds < 1:
        raise ValueError("Set `rounds` to at least 1 to try the task")
    if until is hard_but_fair and judge is None:
        raise ValueError("Set `judge` for `hard_but_fair` or supply your own `until`")
    if isinstance(solver, Agent):
        if times < 1:
            raise ValueError("Set `times` to at least 1 to run a trial")
        if until is hard_but_fair and times < 2:
            raise ValueError("Set `times` to at least 2 for `hard_but_fair` to see both a pass and a failure")
    if rounds > 1 and revise is None and (judge is None or isinstance(judge, Agent)):
        raise ValueError("Give a `revise` function, have a judge function revise the task or set `rounds=1`")

    fork = ws.fork()
    before = None
    while True:
        if isinstance(solver, Agent):
            trials = await solve(fork.at(task), solver, times=times, replacements=times)
        else:
            trials = await solver(fork)
            if not trials.valid:
                raise MinicombError("The solver returned no valid trials. Check why none got a reward.")
        now = Round(before.number + 1 if before else 1, rounds, fork.version, before, trials)
        if isinstance(judge, Agent):
            now = replace(now, why=await explain_failures(fork, trials, judge, task=task))
        elif judge is not None:
            now = replace(now, why=await judge(fork, now))
        passed = until(now)
        if not isinstance(passed, bool):
            if iscoroutine(passed):
                passed.close()
            raise TypeError(f"`until` returned {type(passed).__name__}. Use `def` and return a bool (True to stop).")
        if passed:
            break
        if now.is_last:
            if otherwise is None:
                raise Reject(f"The task needs revision after round {rounds}", problems=remind(now), version=now.task)
            now = otherwise(now)
            break
        if revise is not None:
            await revise(fork, remind(now), now)
        before = now

    await ws.copy(task, of=now.task)
    return now
