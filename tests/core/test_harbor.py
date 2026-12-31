"""Checks and trials for Harbor tasks. The trials run a task's scripts as local processes."""

import subprocess
import sys
from typing import Any

import pytest

from minicomb import Agent, MinicombError, Reject, harbor, step, verify
from minicomb.harbor import solution_fails, solve
from tests.support.fakes import TrialRun
from tests.support.world import KEY, World

TASK = {
    "task.toml": 'schema_version = "1.4"\n',
    "instruction.md": "Write hello.txt.\n",
    "environment/Dockerfile": "FROM python:3.12\n",
    "solution/solve.sh": "echo hello > hello.txt\n",
    "tests/test.sh": "if [ -f hello.txt ]; then echo 1 > reward; else echo 0 > reward; fi\n",
}


def run_solution(run: TrialRun) -> float | None:
    """Run the task's solution and then its tests, which write a reward, all in an empty folder."""
    app = run.folder / "app"
    app.mkdir()
    log = ""
    for script in ("solution/solve.sh", "tests/test.sh"):
        done = subprocess.run(["bash", run.task / script], cwd=app, capture_output=True, text=True)
        log += done.stdout + done.stderr
    (run.folder / "verifier").mkdir()
    (run.folder / "verifier" / "test-stdout.txt").write_text(log)
    reward = app / "reward"
    return float(reward.read_text()) if reward.exists() else None


async def problems_in(world: World, tasks: dict[str, dict[str, str]], check: Any) -> dict[str, list[str]]:
    """What a check finds in each of several tasks."""
    world.trials(run_solution)

    @step
    async def pipeline(ws):
        return list((await verify(ws, [check])).problems)

    items = await world.run(pipeline, tasks)
    assert {item.status for item in items.values()} == {"done"}, [item.reason for item in items.values()]
    return {id: item.value for id, item in items.items()}


@pytest.mark.parametrize("installed", [True, False])
async def test_valid_names_each_file_that_is_missing_or_does_not_parse(world, monkeypatch, installed):
    if not installed:  # Then nothing may import Harbor.
        monkeypatch.setattr(harbor, "distributions", lambda **_: [])
        monkeypatch.setitem(sys.modules, "harbor", None)
    broken = {name.replace("/", "-"): {**TASK} for name in TASK}
    for name in TASK:
        del broken[name.replace("/", "-")][name]

    tasks = {"good": TASK, "bad-toml": {**TASK, "task.toml": "[agent\n"}, "odd": {**TASK, "task.toml": "odd = 1\n"}}

    problems = await problems_in(world, {**tasks, **broken}, harbor.valid)

    assert problems["good"] == []
    assert bool(problems["odd"]) == installed, "only Harbor knows each key"
    assert "task.toml" in " ".join(problems["bad-toml"])
    for name in TASK:
        assert name in " ".join(problems[name.replace("/", "-")])


async def test_oracle_passes_wants_the_full_reward_and_shows_the_log_when_there_is_none(world):
    crash = "echo collecting; echo 'ModuleNotFoundError: yaml' >&2; exit 1\n"
    problems = await problems_in(
        world,
        {
            "good": TASK,
            "half": {**TASK, "tests/test.sh": "echo 0.5 > reward\n"},
            "crash": {**TASK, "tests/test.sh": crash},
        },
        harbor.oracle_passes,
    )

    assert problems["good"] == []
    assert problems["half"]
    assert "ModuleNotFoundError: yaml" in " ".join(problems["crash"])


async def test_noop_fails_wants_the_tests_to_grade_a_solution_that_does_nothing(world):
    problems = await problems_in(
        world,
        {
            "good": TASK,
            "lenient": {**TASK, "tests/test.sh": "echo 1 > reward\n"},
            "crash": {**TASK, "tests/test.sh": "cat hello.txt && echo 1 > reward\n"},
        },
        harbor.noop_fails,
    )

    assert problems["good"] == []
    assert problems["lenient"]
    assert problems["crash"], "tests have to grade wrong work, not crash on it"


@pytest.mark.parametrize(
    ("name", "wrong"),
    [
        ("wrong/typo.sh", {"wrong/typo.sh": "echo hello > helo.txt\n"}),
        ("wrong/copy/", {"wrong/copy/solve.sh": 'cp "$(dirname "$0")"/*.txt .\n', "wrong/copy/helo.txt": "hello"}),
    ],
    ids=["script", "folder"],
)
async def test_solution_fails_wants_the_tests_to_catch_a_wrong_solution(world, name, wrong):
    def files(tests: str) -> dict[str, str]:
        task = {f"task/{name}": content for name, content in {**TASK, "tests/test.sh": tests}.items()}
        return {**task, **wrong}

    problems = await problems_in(
        world,
        {
            "caught": files(TASK["tests/test.sh"]),
            "missed": files("if ls *.txt; then echo 1 > reward; else echo 0 > reward; fi\n"),
            "crash": files("cat hello.txt && echo 1 > reward\n"),
        },
        solution_fails(name, task="task"),
    )

    assert problems["caught"] == []
    assert name.rstrip("/") in " ".join(problems["missed"])
    assert problems["crash"]


async def test_solve_replaces_invalid_trials_and_runs_no_more_than_it_needs(world):
    world.trials([1.0, None, None, 0.0, None, 1.0, 1.0, 1.0])
    world.agent("solver")

    @step
    async def pipeline(ws):
        trials = await solve(ws, Agent("solver"), times=3, replacements=5)
        told = [await trials.logs.read(f"trial-{n}/reward.txt") for n in range(1, 7)]
        assert told == [str(trial.reward) for trial in trials.trials], "each folder belongs to its trial"
        return [trials.valid, trials.passes, trials.pass_rate]

    item = await world.run_one(pipeline, TASK)

    assert item.status == "done", item.reason
    assert item.value == [3, 2, 2 / 3], "an invalid trial never counts as a failure of the solver"
    assert len(world.trial_runs) == 6


async def test_too_few_valid_trials_are_an_error_unless_allowed_and_are_never_saved(world):
    world.trials(lambda run: 1.0 if run.number in (1, 4) or run.number > 7 else None)
    world.agent("solver")
    seen = []

    @step
    async def pipeline(ws):
        fewer = await solve(ws, Agent("solver"), times=3, allow_fewer=True)
        seen.append((fewer.valid, fewer.pass_rate))
        try:
            await solve(ws, Agent("solver"), times=3, replacements=1)
        except MinicombError as error:
            seen.append(isinstance(error, Reject))
            raise

    item = await world.run_one(pipeline, TASK)

    assert seen == [(1, 1.0), False], "a service that stays down is no reason to reject the item"
    assert item.status == "failed"
    assert len(world.trial_runs) == 3 + 4

    again = await world.run_one(pipeline, TASK)

    assert again.status == "done", again.reason
    assert seen[2:] == [(3, 1.0)], "the service is back, so both are tried again"


async def test_a_solver_gets_its_endpoint_and_not_the_solution_and_changes_nothing(world):
    given, keys = [], []

    def trial(run):
        given.append({path.relative_to(run.task).as_posix() for path in run.task.rglob("*") if path.is_file()})
        keys.append(run.endpoint and run.endpoint.key)
        (run.task / "left-behind.log").write_text("A trial runner may write here.")
        return 1.0 if run.solver or "hello" in (run.task / "solution/solve.sh").read_text() else 0.0

    world.trials(trial)
    world.agent("solver")

    @step
    async def pipeline(ws):
        await solve(ws, Agent("solver"), times=1)
        own = await solve(ws, None, times=1)
        reward = await own.logs.read("trial-1/reward.txt")
        assert (own.pass_rate, reward) == (1, "1.0"), "without a solver, its own solution"
        assert await ws.files() == sorted(TASK)
        (await verify(ws, [harbor.oracle_passes, harbor.noop_fails])).require()

    item = await world.run_one(pipeline, TASK)

    assert item.status == "done", item.reason
    assert item.files == TASK
    assert given[:2] == [set(TASK) - {"solution/solve.sh"}, set(TASK)], "the tests are there for grading only"
    assert keys == [KEY, None, None, None]
