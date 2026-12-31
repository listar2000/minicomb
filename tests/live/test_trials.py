"""`solve` with one trivial Harbor task, on Modal and in Docker. Only the last test calls a model."""

import json
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from minicomb import Agent, step
from minicomb.engine.record.inputs import Entry
from minicomb.engine.run.runner import run_pipeline
from minicomb.harbor import Trials, solve
from minicomb.settings import AgentSettings, ServiceSettings, Settings
from tests.live.needs import GATEWAY, MODAL_KEYS, needs
from tests.support.world import last_run, write_files

pytestmark = [pytest.mark.live, pytest.mark.timeout(900)]

TASK = {
    "task.toml": 'schema_version = "1.4"\n\n[verifier]\ntimeout_sec = 60\n\n[agent]\ntimeout_sec = 60\n',
    "instruction.md": "Write the word hello to /app/hello.txt.\n",
    "environment/Dockerfile": "FROM python:3.12-slim\nWORKDIR /app\n",
    "solution/solve.sh": "#!/bin/bash\necho hello > /app/hello.txt\n",
    "tests/test.sh": "#!/bin/bash\n"
    "if grep -q hello /app/hello.txt; then reward=1; else reward=0; fi\n"
    "echo $reward > /logs/verifier/reward.txt\n",
}


@pytest.fixture
def on_modal(tmp_path):
    """Call `solve` for a task, with trials on Modal."""

    async def on_modal(
        solver: Agent | None, times: int, files: dict[str, str] = TASK, **agents: AgentSettings
    ) -> Trials:
        task, records = tmp_path / "hello-task", tmp_path / "records"
        for folder in (task, records):
            shutil.rmtree(folder, ignore_errors=True)
        write_files(task, files)
        ran = []

        @step
        async def pipeline(ws):
            ran.append(await solve(task, solver, times=times, allow_fewer=True))

        harbor = ServiceSettings("harbor", {"environment": {"type": "modal"}}, MODAL_KEYS)
        settings = Settings(
            agents=agents, services={"harbor": harbor}, providers={GATEWAY.provider.name: GATEWAY.provider}
        )
        await run_pipeline(pipeline, [Entry()], records, settings)
        [item] = last_run(records).state().items.values()
        assert item.status == "done", item.reason
        return ran[0]

    return on_modal


@needs(*MODAL_KEYS)
async def test_the_oracle_solves_a_task_and_a_solution_that_does_nothing_gets_no_reward(on_modal):
    solved = await on_modal(None, 2)
    assert [trial.reward for trial in solved.trials] == [1, 1], [trial.error for trial in solved.trials]
    assert [str(trial.folder) for trial in solved.trials] == ["trial-1", "trial-2"]
    assert await solved.logs.exists("trial-2/result.json")

    lazy = {**TASK, "solution/solve.sh": "#!/bin/bash\n"}
    [idle] = (await on_modal(None, 1, lazy)).trials
    assert idle.reward == 0, idle.error

    [ungraded] = (await on_modal(None, 1, {**lazy, "tests/test.sh": "#!/bin/bash\nexit 1\n"})).trials
    assert not ungraded.valid
    assert ungraded.error


@needs(*MODAL_KEYS, GATEWAY.key_env, GATEWAY.model_env)
async def test_a_solver_without_a_network_reaches_its_model(on_modal):
    files = {**TASK, "task.toml": TASK["task.toml"] + 'network_mode = "no-network"\n'}
    # Harbor installs this agent in the sandbox, so its requests come from there.
    solver = AgentSettings(
        "solver",
        harness="mini-swe-agent",
        model=GATEWAY.model,
        provider=GATEWAY.provider.name,
        service="harbor",
    )

    [trial] = (await on_modal(Agent("solver"), 1, files, solver=solver)).trials

    assert trial.passed, trial.error
    assert trial.usage and trial.usage.output_tokens


def _has_compose() -> bool:
    """Whether Docker runs here, with Compose."""
    asked = ["docker", "compose", "ls"]
    return bool(shutil.which("docker")) and subprocess.run(asked, capture_output=True).returncode == 0


@pytest.mark.skipif(not _has_compose(), reason="needs a running Docker with Compose")
@pytest.mark.parametrize("how", [signal.SIGINT, signal.SIGKILL], ids=["Ctrl-C", "a crash"])
def test_an_interrupted_solve_runs_only_the_trials_that_are_missing(tmp_path, how):
    pipeline = """
from minicomb import step
from minicomb.harbor import solve

@step(input="./")
async def pipeline(ws):
    return (await solve(ws, None, times=3)).passes
"""
    options = 'environment = { type = "docker" }\nn_concurrent_trials = 1\n'
    write_files(tmp_path, {"tasks.py": pipeline, "minicomb.toml": f"[service.harbor.options]\n{options}"})
    write_files(tmp_path / "items" / "hello", TASK)
    minicomb = Path(sys.executable).with_name("minicomb")

    def ended() -> dict[str, str]:
        """When each trial that has a reward started."""
        found = {}
        for path in tmp_path.glob("records/runs/*/*/services/harbor/call-1/jobs/from-1/*/result.json"):
            trial = json.loads(path.read_text() or "{}")
            if trial.get("verifier_result"):
                found[path.parent.name] = trial["started_at"]
        return found

    run = subprocess.Popen(
        [minicomb, "run", "tasks.py:pipeline", "items/hello"],
        cwd=tmp_path,
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.default_int_handler),
    )
    while not ended() and run.poll() is None:
        time.sleep(0.2)
    first = ended()
    run.send_signal(how)
    run.wait()
    subprocess.run([minicomb, "resume"], cwd=tmp_path, check=True)

    [item] = last_run(tmp_path / "records").state().items.values()
    assert item.ended["value"] == 3
    assert len(first) < 3, "it was not interrupted in time"
    assert first.items() <= ended().items(), "a trial that had ended ran again"
