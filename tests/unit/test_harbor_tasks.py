"""What the core suite leaves out about checks and trials for Harbor tasks."""

import pytest

from minicomb import Agent, TransientError, harbor, step, verify
from minicomb.harbor import solution_fails, solve
from tests.support.world import World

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


async def test_a_wrong_solution_in_a_folder_gets_no_files_of_the_real_one(world):
    solutions = []

    def trial(run):
        solutions.append({path.name for path in (run.task / "solution").iterdir()})
        return 0.0

    world.trials(trial)
    wrong = {**TASK, "wrong/solve.sh": "cp /solution/heron.txt bird.txt\n"}
    await problems_in(world, [wrong], solution_fails("wrong"))

    assert solutions == [{"solve.sh"}]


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
