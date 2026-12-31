"""Checks for Harbor tasks and explanations of failed trials."""

import json
from collections.abc import Mapping, Sequence

from minicomb import Agent, Check, Workspace, json_matches
from minicomb.harbor import Trials, noop_fails, oracle_passes, solution_fails, valid

__all__ = ["CAUSES", "QUESTION", "explain", "proven"]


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


QUESTION = """\
Why did each trial fail? Judge each trial on its own, from its files and the task.
Draw no conclusions from how many trials failed.

The solver saw `instruction.md` and could explore the machine built from `environment/`. It never saw `solution/`
or `tests/`. In each trial, read what the tests printed in `verifier/` and what the solver did in `agent/`. For a task
with steps, look under `steps/<name>/`.

Compare what the solver did with what each failed test demands. Where could a careful solver have learned about that
requirement? Don't blame the task if reading the instruction or looking around the machine would have settled it.
Check whether the machine worked as promised and whether the test would reject work that is right on a fair reading
of the instruction. The task's own solution knows the tests. A test can be wrong even if that solution passes it."""

CAUSES = {
    "work": "The solver could have known what was asked, but got it wrong or did not finish.",
    "task": (
        "The instruction, the environment or the tests are at fault. "
        "Work that is right on a fair reading of the instruction would fail too."
    ),
}


async def explain(
    ws: Workspace,
    trials: Trials,
    judge: Agent,
    *,
    question: str = QUESTION,
    causes: Mapping[str, str] = CAUSES,
    task: str = "task",
) -> dict[str, dict[str, str]]:
    """Ask `judge` to explain the failed trials from `solve`. Skip trials that got no reward.

    The judge sees only the task in `task` and the failed trials' folders in `trials.logs`. It works on a fork of
    `ws`. After `question` it gets the names and meanings in `causes`, the trials and how to answer.

    Return a `cause` and a `why` for each trial by folder name. A `why` can give the solution away. It is for the
    author, never for a solver. With no failures, return `{}` without starting the judge. Raise `Reject` if the
    judge's last attempt still has problems.
    """
    failed = [trial.folder.name for trial in trials.trials if trial.valid and not trial.passed]
    if not failed:
        return {}

    choices = "\n".join(f"- {name}: {meaning}" for name, meaning in causes.items())
    form = {name: {"cause": "...", "why": "..."} for name in failed}
    prompt = f"""\
{question}

{choices}

The task is in `{task}`. Write `failures.json` in this form, with one entry for each trial under `/reading`.
For `cause`, choose one name from the list above. In `why`, explain in one or two sentences and name the test or
quote the sentence that decides it.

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
        sees=task,
        writes="failures.json",
        reading={name: trials.logs.at(name) for name in failed},
        until=[json_matches("failures.json", schema)],
    )
    return await fork.json("failures.json")
