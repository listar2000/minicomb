"""What the trial runner makes of what Harbor does. A script stands in for Harbor, which needs Docker or a service."""

import asyncio
import json
from collections.abc import Mapping
from typing import Any

import pytest

from minicomb import SettingsError, TransientError
from minicomb.endpoint import OpenAIEndpoint
from minicomb.protocols import Trial
from minicomb.settings import AgentSettings
from minicomb.trials.harbor import HarborRunner
from tests.support.world import write_files

KEY = "sk-secret-0123456789"
SOLVER = AgentSettings(harness="terminus-2", model="some/model", turn_timeout_s=600)

START = """
import json, os, signal, sys, time
from pathlib import Path

job = json.loads(Path(sys.argv[-1]).read_text())
folder = Path(job["jobs_dir"], job["job_name"])

def write_trials(result):
    for n in range(job["n_samples"]):
        trial = folder / f"task__{n}"
        trial.mkdir(parents=True)
        (trial / "result.json").write_text(json.dumps(result))
"""


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Run two trials of a solver, with `script` in place of the `harbor` command."""

    async def run(script: str, files: Mapping[str, str] = {"task.toml": ""}, *, key: str = KEY) -> list[Trial]:
        package = {"harbor/__init__.py": "", "harbor/cli/__init__.py": "", "harbor/cli/main.py": START + script}
        write_files(tmp_path / "stand-in", package)
        monkeypatch.syspath_prepend(tmp_path / "stand-in")
        task = tmp_path / "task"
        write_files(task, files)
        endpoint = OpenAIEndpoint("https://models.example/v1", key)
        return list(await HarborRunner().run(task, SOLVER, endpoint, times=2, out=tmp_path / "out"))

    return run


def result(
    rewards: dict[str, float] | None, error: str = "", *, valid: bool = True, tokens: int = 90, origin: str = "harbor"
) -> str:
    """A script that leaves two trials with this result."""
    fault = {"exception_type": error, "exception_message": "it broke", "exception_traceback": f"{origin}.{error}: it"}
    content: dict[str, Any] = {
        "reward_valid": valid,
        "verifier_result": {"rewards": rewards},
        "exception_info": fault if error else None,
        "agent_result": {"n_output_tokens": tokens},
        "step_results": None,
    }
    return f"write_trials(json.loads({json.dumps(content)!r}))"


@pytest.mark.parametrize(
    ("script", "reward", "reason"),
    [
        (result({"reward": 0.5}), 0.5, None),
        (result({"accuracy": 1}), 1, None),
        (result({"style": 0, "reward": 1}), 1, None),
        (result({"style": 0, "accuracy": 1}), None, "style, accuracy"),
        (result(None, "RewardFileNotFoundError", valid=False), None, "RewardFileNotFoundError: it broke"),
        (result({}, valid=False), None, "no reward"),
        (result({"reward": 0}, "ApiRateLimitError", valid=False), None, "ApiRateLimitError: it broke"),
        (result({"reward": 0}, "AgentTimeoutError"), 0, None),
        (result({"reward": 0}, "AgentTimeoutError", tokens=0), None, "never answered"),
        (result(None, "ImageBuildError", valid=False, origin="modal.exception"), None, "ImageBuildError: it broke"),
    ],
    ids=[
        "graded",
        "one other score",
        "several scores and a reward",
        "several scores",
        "tests that crash",
        "tests that write nothing",
        "a service that failed",
        "a solver that was too slow",
        "a service that never answered",
        "an image that does not build",
    ],
)
async def test_a_trial_has_a_reward_only_if_it_says_something_about_the_solver(run, script, reward, reason):
    trials = await run(script)

    assert [trial.reward for trial in trials] == [reward, reward]
    assert len({trial.folder for trial in trials}) == 2
    for trial in trials:
        assert (trial.folder / "result.json").exists()
        assert trial.error is None if reason is None else reason in trial.error


@pytest.mark.parametrize(
    "script",
    [
        result({"reward": 0}, "ConnectionError", origin="modal.exception"),
        "folder.mkdir(parents=True); sys.exit('modal.exception.ServiceError: try later')",
        "os.kill(os.getpid(), signal.SIGKILL)",
    ],
    ids=["during a trial", "around the trials", "Harbor was killed"],
)
async def test_a_fault_of_the_platform_is_transient_even_if_the_tests_graded_the_trial(run, script):
    with pytest.raises(TransientError):
        await run(script)


async def test_a_task_that_harbor_refuses_gives_trials_that_say_why(run):
    trials = await run("folder.mkdir(parents=True); sys.exit('instruction.md is missing')")

    assert [trial.reward for trial in trials] == [None, None]
    for trial in trials:
        assert "instruction.md is missing" in trial.error
        assert trial.folder.is_dir()


@pytest.mark.parametrize(
    "files",
    [
        {"task.toml": '[[steps]]\nverifier.env = { JUDGE = "${SOME_KEY}" }\n'},
        {"environment/docker-compose.yaml": "services: { main: { environment: { JUDGE: $SOME_KEY } } }\n"},
        {"task.toml": '[environment.env]\nJUDGE = "${MINICOMB_SOLVER_KEY}"\n'},
    ],
    ids=["a step", "compose", "the solver's key"],
)
async def test_a_task_cannot_read_a_key_from_the_environment(run, monkeypatch, files):
    monkeypatch.setenv("SOME_KEY", KEY)

    trials = await run(result({"reward": 1}), files)

    assert [trial.reward for trial in trials] == [None, None]
    assert "_KEY" in trials[0].error


async def test_settings_that_harbor_refuses_are_the_users_mistake(run):
    with pytest.raises(SettingsError, match="no agent terminus-3"):
        await run("sys.exit('no agent terminus-3')")


async def test_harbor_gets_the_key_and_no_file_or_error_keeps_it(run, tmp_path):
    trials = await run(
        "key = os.environ[job['agents'][0]['model_api_key_name']]\n"
        "folder.mkdir(parents=True)\n"
        "(folder / 'agent.log').write_text(f'used {key}')\n"
        "sys.exit(f'{len(key)} characters: {key}')"
    )

    assert f"{len(KEY)} characters: [secret]" in trials[0].error
    written = [path for path in (tmp_path / "out").rglob("*") if path.is_file()]
    assert written
    assert not [path for path in written if KEY in path.read_text()]


async def test_a_placeholder_for_a_key_does_not_damage_the_results(run):
    trials = await run(result({"reward": 1}), key="x")

    assert [trial.reward for trial in trials] == [1, 1]


@pytest.mark.parametrize(
    ("limit", "expected"),
    [("[agent]\ntimeout_sec = 60\n", None), ("[[steps]]\nagent.timeout_sec = 60\n", None), ("", 600)],
    ids=["task", "step", "none"],
)
async def test_a_solver_may_not_work_longer_than_the_task_or_its_settings_allow(run, tmp_path, limit, expected):
    await run(result({"reward": 1}), {"task.toml": limit})

    [job] = tmp_path.glob("out/*/job.json")
    [agent] = json.loads(job.read_text())["agents"]
    assert agent["max_timeout_sec"] == 600
    assert agent["override_timeout_sec"] == expected, "Harbor uses this one in place of the task's"


async def test_a_cancelled_run_waits_until_harbor_has_cleaned_up(run, tmp_path):
    started, cleaned = tmp_path / "started", tmp_path / "cleaned"
    script = f"""
def stop(*_):
    time.sleep(0.2)
    Path({str(cleaned)!r}).touch()
    sys.exit(1)

signal.signal(signal.SIGTERM, stop)
Path({str(started)!r}).touch()
time.sleep(20)
"""
    trials = asyncio.create_task(run(script))
    async with asyncio.timeout(10):
        while not started.exists():
            await asyncio.sleep(0.01)
    trials.cancel()
    with pytest.raises(asyncio.CancelledError):
        await trials

    assert cleaned.exists()
