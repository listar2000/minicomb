"""What the checks of the example `cloud-task-issue-fixing` refuse, and what it decides after a round."""

import sys

import pytest

CONFIG = """
schema_version = "1.4"
artifacts = ["/app"]

[task]
name = "local/finish-a-version"

[metadata]
task_type = "issue_fixing"

[agent]
timeout_sec = 60
"""
WORK = {
    "task/task.toml": CONFIG,
    "task/instruction.md": "Reads fail for some versions.",
    "task/environment/Dockerfile": "FROM python:3.12\nCOPY app /app\n",
    "task/environment/app/store.py": "print('stale')",
    "task/environment/app/runbook.md": "A version is complete when readers can find it.",
    "task/solution/solve.sh": "echo right",
    "task/tests/test.sh": "echo 1 > /logs/verifier/reward.txt",
    "notes/DIFFICULTY.md": "The order of two writes.",
    "notes/journal.md": "Planted in store.py.",
    "notes/shortcut/solve.sh": "echo retry",
}


@pytest.fixture
def checks(load_example):
    load_example("cloud-task-issue-fixing")
    return sys.modules["checks"]


@pytest.fixture
def policy(checks):
    return checks.Policy("floci", 2, 3, 1, 2, "small-1", "pi", "", 60)


async def test_hygiene_names_everything_that_is_wrong_at_once(problems, checks):
    hygiene = checks.hygiene.bind(timeout_s=60, emulator="floci")
    config = CONFIG.replace("issue_fixing", "other").replace("= 60", "= 61").replace('["/app"]', "[]")
    broken = {
        "task/task.toml": config.replace('"1.4"', '"1.3"').replace("local/finish-a-version", " "),
        "task/environment/Dockerfile": "COPY solution /x",
        "task/environment/app/a.pyc": "",
        "task/tests/test.sh": "pytest --exitfirst",
        "notes/journal.md": "",
    }
    files = {**WORK, **broken}
    del files["notes/shortcut/solve.sh"]

    found = await problems(files, hygiene)

    for expected in (
        "schema_version must be '1.4'",
        "name must be a non-empty org/name",
        "task_type must be 'issue_fixing'",
        "timeout_sec must be 60",
        "artifacts must export",
        "must name reward.txt",
        "--exitfirst stops",
        "a.pyc: compiled Python",
        "references solution",
        "notes/journal.md must not be empty",
        "notes/shortcut/solve.sh is required",
    ):
        assert expected in found


async def test_hygiene_finds_nothing_in_a_good_task(problems, checks):
    assert await problems(WORK, checks.hygiene.bind(timeout_s=60, emulator="floci")) == ""


WORK_FAILED = {"trial": "trial-2", "attribution": "work", "where_findable": "runbook.md", "summary": "Too late."}
TASK_FAILED = {"trial": "trial-2", "attribution": "task", "summary": "The rule is nowhere."}


@pytest.mark.parametrize(
    ("failures", "told"),
    [
        ([WORK_FAILED], ""),
        ([TASK_FAILED], ""),
        ([], "missing trial-2"),
        ([WORK_FAILED, WORK_FAILED], "twice"),
        ([WORK_FAILED, {**WORK_FAILED, "trial": "trial-1"}], "name trial-1, which is not a failed trial"),
        ([{**WORK_FAILED, "attribution": "luck"}], "attribution must be one of"),
        ([{**WORK_FAILED, "where_findable": ""}], "names where_findable"),
    ],
)
def test_a_verdict_judges_each_failed_trial_once(checks, failures, told):
    found = " ".join(checks.verdict_problems({"summary": "One failed.", "failures": failures}, ["trial-2"]))
    assert told in found and bool(told) == bool(found)


@pytest.mark.parametrize(
    ("number", "valid", "passes", "failure", "refused", "status"),
    [
        (1, 3, 1, WORK_FAILED, "", "accepted"),
        (1, 3, 2, WORK_FAILED, "", "revising"),
        (1, 3, 0, TASK_FAILED, "", "revising"),
        (1, 3, 2, WORK_FAILED, "It gives the fix away.", "failed_difficulty"),
        (2, 3, 2, WORK_FAILED, "", "failed_difficulty"),
        (2, 3, 1, TASK_FAILED, "", "failed_p0"),
        (1, 2, 0, WORK_FAILED, "", "failed_validation_incomplete"),
        (1, 3, 0, None, "No verdict.", "failed_validation_incomplete"),
    ],
)
def test_a_task_ships_only_if_it_is_hard_and_fair(checks, policy, number, valid, passes, failure, refused, status):
    verdict = failure and {"summary": "One failed.", "failures": [failure]}
    decision = checks.decide({"round": number, "valid": valid, "passes": passes}, verdict, policy, refused)
    assert (decision.status, decision.stop) == (status, status != "revising")
