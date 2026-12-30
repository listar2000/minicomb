"""What the core suite leaves out about checks and trials for Harbor tasks."""

import os
import shutil
from collections.abc import Callable
from dataclasses import replace

import pytest

from minicomb import Agent, TransientError, harbor, step, verify
from minicomb.engine.record import open_record
from minicomb.harbor import solution_fails, solve, valid
from minicomb.protocols import Trial, Usage
from tests.support.fakes import FakeTrialRunner
from tests.support.world import World, read_files, write_files

TASK = {
    "task.toml": 'schema_version = "1.4"\n',
    "instruction.md": "Write the name of a wading bird to bird.txt.\n",
    "environment/Dockerfile": "FROM python:3.12\n",
    "solution/solve.sh": 'cp "$(dirname "$0")/heron.txt" bird.txt\n',
    "solution/heron.txt": "heron\n",
    "tests/test.sh": "grep -q heron bird.txt\n",
}


async def problems_in(world: World, tasks, check) -> list[list[str]]:
    """What a check finds in each of several tasks."""

    @step
    async def pipeline(ws):
        return list((await verify(ws, [check])).problems)

    items = await world.run(pipeline, {f"task-{n}": files for n, files in enumerate(tasks)})
    assert {item.status for item in items.values()} == {"done"}, [item.reason for item in items.values()]
    return [item.value for item in items.values()]


@pytest.mark.parametrize(
    ("change", "told"),
    [
        ({"task.toml": "[agent]\ntimeout = 60\n"}, "agent.timeout"),
        ({"task.toml": '[agent]\ntimeout_sec = "a minute"\n[verifier]\ntimeout_sec = "two"\n'}, "verifier.timeout_sec"),
        ({"task.toml": '[task]\nname = "wading-bird"\n'}, "org/name"),
        ({"tests/.harborignore": "*.sh\n"}, "tests/test.sh"),
        ({"task.toml": '[environment]\nos = "windows"\n'}, "tests/test.bat"),
        ({"instruction.md": "\n"}, "instruction.md"),
    ],
    ids=["unknown key", "wrong types", "bad name", "ignored tests", "other system", "empty instruction"],
)
async def test_valid_finds_what_harbor_ignores_or_refuses(world, change, told):
    pytest.importorskip("harbor")

    changed = {**TASK, **change}
    good, bad, again = await problems_in(world, [TASK, changed, changed], harbor.valid)

    assert good == []
    assert told in " ".join(bad)
    assert bad == again, "`patience` has to see that a problem repeats"


async def test_valid_finds_a_link_that_leads_out_of_the_task(world, tmp_path):
    write_files(tmp_path, TASK)
    (tmp_path / "environment" / "birds").symlink_to("/workspace/birds")
    (tmp_path / "tests" / "answer.txt").symlink_to("../solution/heron.txt")

    @step
    async def pipeline(ws):
        await ws.copy(tmp_path, "task")
        return list((await verify(ws, [harbor.valid.at("task")])).problems)

    item = await world.run_one(pipeline)

    [problem] = item.value
    assert "environment/birds" in problem


async def test_a_wrong_solution_in_a_folder_gets_no_files_of_the_real_one(world):
    solutions = []

    def trial(run):
        solutions.append({path.name for path in (run.task / "solution").iterdir()})
        return 0.0

    world.trials(trial)
    wrong = {**TASK, "wrong/solve.sh": "cp /solution/heron.txt bird.txt\n"}
    await problems_in(world, [wrong], solution_fails("wrong"))

    assert solutions == [{"solve.sh"}]


def test_a_report_names_the_check_as_the_pipeline_does():
    assert solution_fails("wrong").name == "solution_fails"


async def test_a_problem_shows_how_long_output_ends_and_not_a_file_that_a_link_leads_to(world, tmp_path):
    (tmp_path / "private.txt").write_text("a private note")

    def trial(run):
        (run.folder / "agent").mkdir()
        (run.folder / "agent" / "oracle.txt").symlink_to(tmp_path / "private.txt")
        (run.folder / "verifier").mkdir()
        (run.folder / "verifier" / "test-stdout.txt").write_text("installing\n" * 10_000 + "1 failed: no wading bird")

    world.trials(trial)
    [[problem]] = await problems_in(world, [TASK], harbor.oracle_passes)

    assert "no wading bird" in problem
    assert len(problem) < 10_000
    assert "a private note" not in problem


async def test_an_agent_finds_a_summary_of_the_trials_beside_their_files(world):
    def trial(run):
        if run.number == 3:
            return None
        fault = {"exception_type": "AgentTimeoutError", "exception_message": f"too slow in trial {run.number}"}
        if run.number == 1:
            files = {"verifier/test-stdout.txt": "output 1", "verifier/pytest.log": "log 1"}
            files["result.json"] = {"exception_info": fault, "step_results": None}
        else:
            files = {"steps/build/verifier/test-stdout.txt": "output 2"}
            files["result.json"] = {"exception_info": None, "step_results": [{"exception_info": fault}]}
        write_files(run.folder, files)
        return float(run.number == 2)

    world.agent("solver")
    world.trials(trial)

    @step
    async def pipeline(ws):
        trials = await solve(ws, Agent("solver"), times=3, allow_fewer=True)
        return (await trials.logs.read("summary.md")).split("\n## ")

    summary, failed, passed, invalid = (await world.run_one(pipeline, TASK)).value

    assert "1 of 3 trials passed" in summary
    assert all(text in failed for text in ["trial-1", "failed", "AgentTimeoutError: too slow", "output 1", "log 1"])
    assert all(text in passed for text in ["trial-2", "passed", "too slow in trial 2", "steps/build", "output 2"])
    assert all(text in invalid for text in ["trial-3", "no reward", "the trial's sandbox died"])


async def test_a_problem_shows_only_the_first_of_many_log_files(world):
    def trial(run):
        write_files(run.folder, {f"verifier/{n:02}.log": f"line {n:02}" for n in range(30)})
        write_files(run.folder, {"verifier/test-stdout.txt": "line of the tests"})
        return 0.0

    world.trials(trial)
    [[problem]] = await problems_in(world, [TASK], harbor.oracle_passes)

    assert (problem.count("line "), "21 more files" in problem, "line of the tests" in problem) == (10, True, True)


async def test_the_folder_of_a_trial_is_still_there_after_a_resume(world):
    world.agent("solver")
    world.trials([1.0, None, 0.0])
    told = []

    @step
    async def pipeline(ws):
        trials = await solve(ws, Agent("solver"), times=2, replacements=1)
        told.append([(trial.folder / "reward.txt").read_text() for trial in trials.trials])
        assert len(told) == 2, "the first run stops here"

    assert (await world.run_one(pipeline, TASK)).status == "failed"
    assert (await world.run_one(pipeline, TASK)).status == "done"

    assert told == [["1.0", "None", "0.0"]] * 2
    assert len(world.trial_runs) == 3


def lock(folder):
    for path in folder.glob("*/*"):
        path.chmod(0)


@pytest.mark.parametrize(
    "lose",
    [shutil.rmtree, pytest.param(lock, marks=pytest.mark.skipif(os.geteuid() == 0, reason="root may read every file"))],
)
async def test_a_saved_solve_stores_its_trials_once_and_runs_again_without_them(world, lose):
    world.agent("solver")
    world.trials([1.0])
    told = []

    @step
    async def pipeline(ws):
        trials = await solve(ws, Agent("solver"), times=1)
        told.append(await trials.logs.read("trial-1/reward.txt"))
        assert len(told) == 3, "the first two runs stop here"

    await world.run_one(pipeline, TASK)
    kept = {path.relative_to(world.out).as_posix(): path.stat().st_ino for path in world.out.rglob("reward.txt")}
    world.out = world.out.rename(world.out.with_name("moved"))
    await world.run_one(pipeline, TASK)

    assert kept.keys() == {"harbor/item-solver-1/fake-1/reward.txt", "logs/item-solver-1/trial-1/reward.txt"}
    assert len({*kept.values()}) == 1, "two names of one file"
    assert (told, len(world.trial_runs)) == (["1.0", "1.0"], 1)

    lose(world.out / "logs")
    world.trials([0.0])
    item = await world.run_one(pipeline, TASK)

    assert item.status == "done", item.reason
    assert told[2] == "0.0"


async def test_every_trial_stays_in_the_record_even_if_its_call_is_not_saved(world):
    world.agent("solver")
    world.trials([1.0, TransientError("the platform is full"), None])

    @step
    async def pipeline(ws):
        await verify(ws, [harbor.oracle_passes])
        await solve(ws, Agent("solver"), times=1)

    item = await world.run_one(pipeline, TASK)

    assert item.status == "failed"
    kept = {path.name: read_files(path) for path in (world.out / "harbor").iterdir()}
    assert kept == {
        "item-oracle_passes-1": {"fake-1/reward.txt": "1.0"},
        "item-solver-1": {},
        "item-solver-2": {"fake-3/reward.txt": "None"},
    }


async def test_trials_that_the_platform_spoiled_run_again_with_the_task_as_it_was(world):
    world.agent("solver")

    def trial(run):
        clean = not (run.task / "left-behind.log").exists()
        (run.task / "left-behind.log").write_text("A trial runner may write here.")
        if run.number == 1:
            raise TransientError("the platform is full")
        return 1.0 if clean and run.number > 2 else None

    world.trials(trial)

    @step
    async def pipeline(ws):
        trials = await solve(ws, Agent("solver"), times=1, replacements=1)
        return [trial.reward for trial in trials.trials]

    item = await world.run_one(pipeline, TASK)

    assert item.value == [None, 1.0], item.reason


async def test_a_person_sees_how_many_of_several_trials_have_ended(world, monkeypatch):
    run = FakeTrialRunner.run

    async def tell_and_run(self, *arguments, on_ended=None, **named):
        if on_ended:
            on_ended(1)
        return await run(self, *arguments, **named)

    monkeypatch.setattr(FakeTrialRunner, "run", tell_and_run)
    world.agent("solver")
    world.trials([1.0, 1.0, TransientError("the platform is full"), 1.0, None, 0.0])

    @step
    async def pipeline(ws):
        await solve(ws, Agent("solver"), times=1)
        await solve(ws, Agent("solver"), times=2, replacements=1)

    await world.run_one(pipeline, TASK)

    events = [event for event in open_record(world.out).events() if event.kind == "trials_ended"]
    told = [(event.data["ended"], event.data["trials"]) for event in events]
    first = [(0, 2), (1, 2), (0, 0)]
    assert told == [*first, *first, (2, 3), (3, 3), (0, 0)], "one trial says nothing, and the first two were repeated"


def change_trials(monkeypatch, change: Callable[[Trial], Trial]) -> None:
    """Let the trial runner return what `change` makes of each trial."""
    run = FakeTrialRunner.run

    async def run_and_change(self, *arguments, **named):
        return [change(trial) for trial in await run(self, *arguments, **named)]

    monkeypatch.setattr(FakeTrialRunner, "run", run_and_change)


def let_trials_spend(monkeypatch, *usages: Usage | None) -> None:
    """Say what each trial spent, in order."""
    left = list(usages)
    change_trials(monkeypatch, lambda trial: replace(trial, usage=left.pop(0)))


async def test_a_trial_that_fails_the_same_way_again_gives_the_same_problem(world, monkeypatch):
    change_trials(monkeypatch, lambda trial: replace(trial, error=f"no file at {trial.folder}/verifier/reward.txt"))
    world.trials([None, None])

    first, second = await problems_in(world, [TASK, TASK], harbor.oracle_passes)

    assert "no file at verifier/reward.txt" in first[0]
    assert first == second, "`patience` has to see that a problem repeats"


async def test_what_a_solver_spent_is_in_the_cost_of_the_run_once(world, monkeypatch):
    let_trials_spend(monkeypatch, None, Usage(100, 10, 0.5), Usage(200, 20, 0.25), Usage(300, 30, 0.25))
    world.agent("solver")
    world.trials([1.0, 1.0, None, 0.0])
    runs = []

    @step
    async def pipeline(ws):
        await solve(ws, None, times=1)
        await solve(ws, Agent("solver"), times=2, replacements=1)
        runs.append(1)
        assert len(runs) == 2, "the first run stops here"

    for status in ("failed", "done"):
        assert (await world.run_one(pipeline, TASK)).status == status
        assert (world.state.tokens, world.state.cost_usd) == (660, 1.0)
        assert not world.state.some_cost_unknown, "the task's own solution costs nothing"


@pytest.mark.parametrize("usage", [None, Usage(100, 10, None)], ids=["nothing known", "cost unknown"])
async def test_a_trial_with_an_unknown_cost_makes_the_cost_of_the_run_incomplete(world, monkeypatch, usage):
    let_trials_spend(monkeypatch, usage, Usage(100, 10, 0.5))
    world.agent("solver")
    world.trials([1.0, 1.0])

    @step
    async def pipeline(ws):
        await solve(ws, Agent("solver"), times=2)

    await world.run_one(pipeline, TASK)

    assert world.state.cost_usd == 0.5
    assert world.state.some_cost_unknown


async def test_trials_that_the_platform_cut_off_make_the_cost_of_the_run_incomplete(world, monkeypatch):
    let_trials_spend(monkeypatch, Usage(100, 10, 0.5))
    world.agent("solver")
    world.trials([TransientError("the platform is full"), 1.0])

    @step
    async def pipeline(ws):
        await solve(ws, Agent("solver"), times=1)

    item = await world.run_one(pipeline, TASK)

    assert item.status == "done", item.reason
    assert world.state.cost_usd == 0.5
    assert world.state.some_cost_unknown


# What nobody has repaired yet


@pytest.mark.xfail(strict=True, reason="Trials run with an empty folder when the path of the task is wrong.")
async def test_a_task_that_is_not_there_is_an_error_before_any_trial(world, tmp_path):
    @step
    async def pipeline(ws):
        await solve(tmp_path / "tsak", None, times=1)

    world.trials([1.0])
    item = await world.run_one(pipeline)

    assert item.status == "failed" and not world.trial_runs


@pytest.mark.xfail(strict=True, reason="TOML that is nested too deeply raises `RecursionError`, so the item fails.")
async def test_a_task_toml_that_python_cannot_read_is_a_problem(world):
    @step
    async def pipeline(ws):
        return (await verify(ws, [valid])).problems

    item = await world.run_one(pipeline, {"task.toml": f"x = {'[' * 5000}{']' * 5000}"})

    assert any("task.toml" in problem for problem in item.value or []), item.reason
