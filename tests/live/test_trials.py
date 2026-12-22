"""The built-in trial runner with one trivial Harbor task, on Modal. Only the last test calls a model."""

import os

import pytest

from minicomb.plugins.endpoint import OpenAIEndpoint
from minicomb.settings import AgentSettings, load_plugin
from tests.live.needs import GATEWAY_KEY, GATEWAY_URL, MODAL_KEYS, MODEL, needs
from tests.support.world import write_files

pytestmark = [pytest.mark.live, pytest.mark.timeout(900), needs(*MODAL_KEYS)]

TASK = {
    "task.toml": 'schema_version = "1.4"\n\n[verifier]\ntimeout_sec = 60\n\n[agent]\ntimeout_sec = 60\n',
    "instruction.md": "Write the word hello to /app/hello.txt.\n",
    "environment/Dockerfile": "FROM python:3.12-slim\nWORKDIR /app\n",
    "solution/solve.sh": "#!/bin/bash\necho hello > /app/hello.txt\n",
    "tests/test.sh": "#!/bin/bash\n"
    "if grep -q hello /app/hello.txt; then reward=1; else reward=0; fi\n"
    "echo $reward > /logs/verifier/reward.txt\n",
}


async def test_the_oracle_solves_a_task_and_a_solution_that_does_nothing_gets_no_reward(tmp_path):
    runner = load_plugin("trials", "harbor", {"environment": "modal"})
    task = tmp_path / "hello-task"
    write_files(task, TASK)

    solved = await runner.run(task, None, None, times=2, out=tmp_path / "solved")
    assert [trial.reward for trial in solved] == [1, 1], [trial.error for trial in solved]
    folders = {trial.folder for trial in solved}
    assert len(folders) == 2
    for folder in folders:
        assert folder.is_relative_to(tmp_path / "solved")
        assert any(path.is_file() for path in folder.rglob("*"))

    (task / "solution" / "solve.sh").write_text("#!/bin/bash\n")
    [idle] = await runner.run(task, None, None, times=1, out=tmp_path / "idle")
    assert idle.reward == 0, idle.error

    (task / "tests" / "test.sh").write_text("#!/bin/bash\nexit 1\n")
    [ungraded] = await runner.run(task, None, None, times=1, out=tmp_path / "ungraded")
    assert not ungraded.valid
    assert ungraded.error


@needs(GATEWAY_KEY, MODEL)
async def test_a_solver_without_a_network_reaches_its_model_and_leaves_no_key_behind(tmp_path):
    runner = load_plugin("trials", "harbor", {"environment": "modal"})
    task = tmp_path / "hello-task"
    write_files(task, {**TASK, "task.toml": TASK["task.toml"] + 'network_mode = "no-network"\n'})
    # Harbor installs this agent in the sandbox, so its requests come from there.
    solver = AgentSettings("solver", harness="mini-swe-agent", model=os.environ[MODEL])
    key = os.environ[GATEWAY_KEY]

    [trial] = await runner.run(task, solver, OpenAIEndpoint(GATEWAY_URL, key), times=1, out=tmp_path / "out")

    assert trial.passed, trial.error
    assert trial.usage and trial.usage.output_tokens
    assert not [p for p in tmp_path.rglob("*") if p.is_file() and key.encode() in p.read_bytes()]
