"""`examples/cloud-task-issue-fixing` from a source package to a task, with scripted agents and trials."""

import json
import tarfile

import pytest

from minicomb import verify
from tests.support.world import score, write_files

PACKAGE = {
    "package/README.md": "A summary.",
    "package/materials.json": [],
    "package/data/issue.md": "Reads fail.",
    "package/record.json": {"accepted": True},
    "package/report.json": {
        "seed_id": "dataset-versions",
        "source": {"title": "Reads fail after a retry", "canonical_url": "https://example.com/issues/1"},
        "mechanisms": [{"name": "Two writes", "description": "The index comes last."}],
        "invariants": [],
        "failure_modes": [],
        "opportunities": [{"title": "Finish a version", "opportunity_id": "o1"}],
        "approximation": {},
        "limitations": [],
    },
}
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
SETTINGS = {"solver_model": "small-1", "solver_agent": "pi", "solver_effort": "", "solver_timeout_s": 60}


CHEATED = 2.0
"""The reward of a solver that wrote it itself."""


def solution_or(solver):
    """Trials in which only the task's own solution passes, and those of the solver go as `solver` says: a reward, or
    None for a trial without one."""

    def trial(run):
        if not run.solver:
            return float((run.task / "solution/solve.sh").read_text() == WORK["task/solution/solve.sh"])
        reward = solver(run)
        if reward is None:
            return None
        command = "echo 2 > /logs/verifier/reward.txt" if reward == CHEATED else "ls /logs/verifier"
        calls = [{"function_name": "bash", "arguments": {"command": command}}]
        steps = [{"model_name": "small-1", "message": "I changed the order.", "tool_calls": calls}]
        write_files(
            run.folder,
            {
                "agent/trajectory.json": {"agent": {"name": "pi"}, "steps": steps},
                "result.json": {"verifier_result": {"rewards": {"reward": reward}}},
                "verifier/test-stdout.txt": "1 passed" if reward else "FAILED test_reads.py::test_late\n1 failed",
                "artifacts/app/store.py": "print('new')",
            },
        )
        return reward

    return trial


def verdict(*failures, summary="All passed.") -> str:
    return json.dumps({"summary": summary, "failures": failures})


@pytest.fixture
def pipeline(world, load_example):
    world.agent("solver")
    world.agent("author", lambda reply: write_files(reply.folder, WORK))
    world.arguments = {**SETTINGS, "max_rounds": 2}
    return load_example("cloud-task-issue-fixing")


async def test_a_task_that_is_too_easy_is_revised_until_the_solver_fails_for_its_own_reasons(world, pipeline):
    def author(reply):
        assert reply.exists("brief.md") and reply.exists("knowledge/authoring.md") and reply.exists("environment.md")
        wrong = {"task/tests/test.sh": "pytest -x", "task/environment/app/a.pyc": "", "brief.md": "Mine."}
        write_files(reply.folder, WORK | (wrong if reply.number == 1 else {}))
        if reply.number == 2:
            assert "Two writes" in reply.read("brief.md"), "what is not the author's to write is as it was"
            (reply.folder / "task/environment/app/a.pyc").unlink()

    def steward(reply):
        if reply.session == 1:
            assert reply.read("history/round-1/trial-1/trial.md").startswith("# trial digest — pi")
            assert json.loads(reply.read("history/round-1/probe.json"))["reruns"] == 2
            reply.write("workbench/repro.sh", "echo late")
            reply.write("history/round-1/probe.json", "{}")
            assert not reply.exists("history/round-1/verdict.json")
            reply.write("verdict.json", "[]" if reply.number == 1 else verdict())
            if reply.number > 1:
                reply.write("notes/journal.md", WORK["notes/journal.md"] + "\nToo easy, so two writers now.")
                wording = "Swap the two writes." if reply.number == 2 else "It fails with two writers."
                reply.write("task/instruction.md", wording)
        else:
            assert reply.read("workbench/repro.sh") == "echo late", "the workbench is there in the next sitting"
            assert reply.exists("history/round-1/verdict.json") and not reply.exists("verdict.json")
            assert reply.read("history/round-2/task/instruction.md") == "It fails with two writers."
            assert reply.read("history/round-1/task/instruction.md") == WORK["task/instruction.md"]
            row = {"trial": "trial-2", "attribution": "work", "where_findable": "runbook.md", "summary": "Too late."}
            reply.write("verdict.json", verdict(row, summary="One stopped early."))
            reply.write("notes/journal.md", reply.read("notes/journal.md") + "\nIt ships.")
            reply.write("task/instruction.md", "A last thought.")

    def editor(reply):
        assert sorted(path.name for path in reply.folder.iterdir()) == ["after", "before"], "the editor sees no more"
        assert reply.read("before/instruction.md") == WORK["task/instruction.md"]
        assert not reply.exists("after/environment/app/runbook.md"), "it did not change"
        text = reply.read("after/instruction.md")
        gives_away = "Swap" in text
        return {"no_giveaway": score(0 if gives_away else 1, ("after/instruction.md", text), why="It names the fix.")}

    # The second trial has no reward, and the third one is of no use, so two more take their place. In the second round,
    # one fails.
    rewards = [1.0, None, CHEATED, 1.0, 1.0, 1.0, 0.0, 1.0]
    world.agent("author", author)
    world.agent("steward", steward)
    world.agent("editor", editor)
    world.trials(solution_or(lambda run: rewards.pop(0)))
    # What ran before the run was stopped in the second sitting is not paid for again.
    await world.interrupt(pipeline.issue_fixing, {"item": PACKAGE}, agent="steward", reply=4)
    item = await world.run_one(pipeline.issue_fixing, PACKAGE)

    assert item.status == "done", item.reason
    assert item.value == {"task_slug": "local/finish-a-version", "status": "accepted", "rounds": 2}
    assert len(world.replies("author")) == 2 and len(world.replies("steward")) == 5 and rewards == []
    first = world.replies("author")[1].message
    assert "-x stops the verifier" in first and "a.pyc" in first and "brief.md" in first
    told = [reply.message for reply in world.replies("steward")]
    assert "verdict.json must be a JSON object" in told[1] and "must gain this sitting's entry" in told[1]
    assert "It names the fix." in told[2]
    assert len(world.replies("editor")) == 2, "nobody asks about the wording of a task that ships as it is"

    assert {name.split("/")[0] for name in item.files} == {"task", "notes", "history", "record.json"}
    assert item.files["task/instruction.md"] == "It fails with two writers.", "what was probed is what ships"
    record = json.loads(item.files["record.json"])
    assert record["hashes"].keys() == {name.removeprefix("task/") for name in item.files if name.startswith("task/")}
    assert [row["rewards"] for row in record["rounds"]] == [[1.0, 1.0, 1.0], [1.0, 0.0, 1.0]]
    assert record["rounds"][1]["work_failures"] == 1 and record["rounds"][1]["verdict"] == "One stopped early."
    row = json.loads(item.files["history/round-2/probe.json"])["trials"][1]
    assert row["failed_tests"] == ["test_reads.py::test_late"] and row["submission"]
    with tarfile.open(world.out / "results/item/history/round-2/trial-2/submission.tar.gz") as archive:
        assert "app/store.py" in archive.getnames()


async def test_a_revision_that_never_passes_leaves_the_task_as_it_was_probed(world, pipeline):
    def steward(reply):
        row = {"trial": "trial-1", "attribution": "task", "summary": "The rule is nowhere."}
        reply.write("verdict.json", verdict(row))
        reply.write("notes/journal.md", WORK["notes/journal.md"] + f"\nTry {reply.number}.")
        reply.write("workbench/try.md", "It needs a runbook.")
        reply.write("task/tests/test.sh", "pytest --maxfail 1")

    rewards = [0.0, 1.0, 1.0]
    world.agent("steward", steward)
    world.agent("editor", [])
    world.trials(solution_or(lambda run: rewards.pop(0)))
    world.limits = {"attempts": 2}
    item = await world.run_one(pipeline.issue_fixing, PACKAGE)

    assert item.status == "done", item.reason
    assert item.value["status"] == "failed_p0" and item.value["rounds"] == 1
    record = json.loads(item.files["record.json"])
    assert "The rule is nowhere." in record["reason"] and "never passed its checks" in record["reason"]
    assert record["rounds"][0]["task_faults"] == 1
    assert item.files["task/tests/test.sh"] == WORK["task/tests/test.sh"]
    assert item.files["notes/journal.md"].endswith("Try 2.")


@pytest.mark.parametrize("errors", ["said nothing", "the provider was down"])
async def test_a_round_without_enough_trials_ends_the_task_or_waits_for_the_provider(world, pipeline, errors):
    def solver(run):
        if errors == "the provider was down":
            write_files(run.folder, {"result.json": {"exception_info": {"exception_type": "ApiOverloadedError"}}})
            write_files(run.folder, {"agent/trajectory.json": {"steps": [{"message": "Hm."}]}})
        return None

    world.trials(solution_or(solver))
    world.arguments["replacements"] = 0
    item = await world.run_one(pipeline.issue_fixing, PACKAGE)

    if errors == "said nothing":
        assert item.value["status"] == "failed_validation_incomplete", item.reason
        assert "task/instruction.md" in item.files
    else:
        assert item.status == "failed" and "Run the item again once it recovers" in item.reason


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"package/record.json": {"accepted": False}}, "was not accepted by its judge"),
        ({"package/report.json": {"seed_id": "x"}}, "canonical_url"),
        ({"package/data/issue.md": None}, "no package/data/"),
    ],
)
async def test_a_package_that_cannot_become_a_task_costs_nothing(world, pipeline, changes, reason):
    files = {name: content for name, content in {**PACKAGE, **changes}.items() if content is not None}
    item = await world.run_one(pipeline.issue_fixing, files)
    assert item.status == "rejected" and reason in item.reason
    assert world.replies("author") == []


async def test_hygiene_names_everything_that_is_wrong_at_once(world, pipeline):
    from checks import hygiene

    config = CONFIG.replace("issue_fixing", "other").replace("= 60", "= 61").replace('["/app"]', "[]")
    broken = {
        "task/task.toml": config.replace('"1.4"', '"1.3"').replace("local/finish-a-version", " "),
        "task/environment/Dockerfile": "COPY solution /x",
        "task/tests/test.sh": "pytest --exitfirst",
        "notes/journal.md": "",
    }
    files = {**WORK, **broken}
    del files["notes/shortcut/solve.sh"]

    async def look(ws):
        checks = [hygiene.bind(timeout_s=60, emulator="floci")]
        problems = "\n".join((await verify(ws, checks)).problems)
        for expected in (
            "schema_version must be '1.4'",
            "name must be a non-empty org/name",
            "task_type must be 'issue_fixing'",
            "timeout_sec must be 60",
            "artifacts must export",
            "must name reward.txt",
            "--exitfirst stops",
            "references solution",
            "notes/journal.md must not be empty",
            "notes/shortcut/solve.sh is required",
        ):
            assert expected in problems

    world.arguments = {}
    await world.in_step(look, files)
