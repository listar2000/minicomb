"""What the trial runner makes of what Harbor does. A script stands in for Harbor, which needs Docker or a service."""

import asyncio
import json
import math
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import modal
import pytest

from minicomb import SettingsError, TransientError
from minicomb.plugins.endpoint import OpenAIEndpoint
from minicomb.plugins.trials.harbor import HarborRunner
from minicomb.protocols import Trial, Usage
from minicomb.settings import AgentSettings
from tests.support.world import write_files

KEY = "sk-secret-0123456789"
SOLVER = AgentSettings(harness="terminus-2", model="some/model", turn_timeout_s=600)

PRINTED = """Command failed (exit 1): python page.py
Traceback (most recent call last):
  File "page.py", line 1, in <module>
modal.exception.ConnectionError: no route to Modal"""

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

    async def run(
        script: str, files: Mapping[str, str] = {"task.toml": ""}, *, key: str = KEY, **options: Any
    ) -> list[Trial]:
        package = {"harbor/__init__.py": "", "harbor/cli/__init__.py": "", "harbor/cli/main.py": START + script}
        write_files(tmp_path / "stand-in", package)
        monkeypatch.syspath_prepend(tmp_path / "stand-in")
        task = tmp_path / "task"
        write_files(task, files)
        endpoint = OpenAIEndpoint("https://models.example/v1", key)
        return list(await HarborRunner(**options).run(task, SOLVER, endpoint, times=2, out=tmp_path / "out"))

    return run


@pytest.fixture
def forgotten(tmp_path, monkeypatch):
    """The sandbox on Modal that Harbor forgot. It has the tags that Harbor was told to give to its sandboxes."""
    monkeypatch.setenv("MODAL_TOKEN_ID", "ak-of-this-machine")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "as-of-this-machine")
    sandbox = SimpleNamespace(running=True, reachable=True)

    async def lookup(*_, **__):
        if not sandbox.reachable:
            raise modal.exception.ConnectionError("no route to Modal")
        return SimpleNamespace(app_id="ap-1")

    async def terminate():
        sandbox.running = False

    async def running(*, app_id, tags):
        jobs = [json.loads(job.read_text()) for job in tmp_path.glob("out/*/job.json")]
        if tags in [job["environment"]["kwargs"]["labels"] for job in jobs]:
            yield SimpleNamespace(terminate=SimpleNamespace(aio=terminate))

    monkeypatch.setattr(modal, "App", SimpleNamespace(lookup=SimpleNamespace(aio=lookup)))
    monkeypatch.setattr(modal, "Sandbox", SimpleNamespace(list=SimpleNamespace(aio=running)))
    return sandbox


def spent(
    input_tokens: int | None, output_tokens: int | None, cost_usd: float | None, cached: int | None = None
) -> dict[str, Any]:
    tokens = {"n_input_tokens": input_tokens, "n_cache_tokens": cached, "n_output_tokens": output_tokens}
    return {**tokens, "cost_usd": cost_usd}


SPENT = spent(500, 90, 0.5)


def result(
    rewards: dict[str, float] | None,
    error: str = "",
    message: str = "it broke",
    *,
    valid: bool = True,
    agent: dict[str, Any] | None = SPENT,
    steps: list[dict[str, Any]] | None = None,
    origin: str = "harbor",
) -> str:
    """A script that leaves two trials with this result."""
    traceback = f'Traceback (most recent call last):\n  File "trial.py", line 1, in run\n{origin}.{error}: {message}\n'
    fault = {"exception_type": error, "exception_message": message, "exception_traceback": traceback}
    content: dict[str, Any] = {
        "reward_valid": valid,
        "verifier_result": {"rewards": rewards},
        "exception_info": fault if error else None,
        "agent_result": agent,
        "step_results": steps and [{"exception_info": None, "agent_result": step} for step in steps],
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
        (result({"reward": 0}, "AgentTimeoutError", agent=spent(0, 0, 0)), None, "never answered"),
        (result({"reward": 0}, "NonZeroAgentExitCodeError", PRINTED), 0, None),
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
        "a solver whose own program failed on Modal",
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
        result({"reward": 1}) + "; os.remove(folder / 'task__1' / 'result.json')",
        result({"reward": 1}) + "; (folder / 'task__1' / 'result.json').write_text('{')",
    ],
    ids=["during a trial", "around the trials", "Harbor was killed", "a missing result", "half a result"],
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


@pytest.mark.parametrize("environment", ["docker", "modal"])
async def test_harbor_has_no_secret_under_a_name_that_a_task_could_guess(
    run, forgotten, tmp_path, monkeypatch, environment
):
    # Harbor gives a task any variable that it names, and Docker Compose does too.
    secrets = {name: f"secret of {name}" for name in ["OPENAI_API_KEY", "DOCKER_AUTH_CONFIG", "IN_ENV", "IN_ENV_LOCAL"]}
    monkeypatch.setenv("OPENAI_API_KEY", secrets["OPENAI_API_KEY"])
    monkeypatch.setenv("DOCKER_AUTH_CONFIG", secrets["DOCKER_AUTH_CONFIG"])
    write_files(tmp_path / "stand-in", {".env": f"IN_ENV='{secrets['IN_ENV']}'"})
    write_files(tmp_path / "project", {".env.local": f"IN_ENV_LOCAL='{secrets['IN_ENV_LOCAL']}'"})
    monkeypatch.chdir(tmp_path / "project")
    script = f"""
from dotenv import load_dotenv

load_dotenv()  # As LiteLLM does, which looks in the folders above its own.
load_dotenv(Path.cwd() / ".env.local")  # As Harbor does.
seen = {{"variables": dict(os.environ), "key": job["agents"][0]["model_api_key_name"]}}
with Path({str(tmp_path / "seen")!r}).open("a") as file:
    print(json.dumps(seen), file=file)
{result({"reward": 1})}
"""
    names = []
    for _ in range(2):
        await run(script, environment=environment)
        [*_, line] = (tmp_path / "seen").read_text().splitlines()
        seen = json.loads(line)
        assert seen["variables"].pop(seen["key"]) == KEY
        assert not {KEY, "ak-of-this-machine", "as-of-this-machine", *secrets.values()} & {*seen["variables"].values()}
        names.append(seen["key"])
    assert names[0] != names[1]


async def test_harbor_finds_the_modal_token_in_a_file_that_is_gone_afterwards(run, forgotten, tmp_path):
    seen = tmp_path / "seen"
    await run(
        f"config = Path.home() / '.modal.toml'\n"
        f"Path({str(seen)!r}).write_text(f'{{config}}\\n{{config.read_text()}}')\n" + result({"reward": 1}),
        environment="modal",
    )

    config, *lines = seen.read_text().splitlines()
    assert 'token_id = "ak-of-this-machine"' in lines
    assert 'token_secret = "as-of-this-machine"' in lines
    assert not Path(config).exists()


async def test_a_task_with_a_link_that_leads_out_of_it_is_refused(run, tmp_path):
    write_files(tmp_path, {"private.txt": "private", "task/environment/data.txt": "data"})
    (tmp_path / "task" / "environment" / "notes.md").symlink_to(tmp_path / "private.txt")
    (tmp_path / "task" / "data.txt").symlink_to("environment/data.txt")

    trials = await run(result({"reward": 1}))

    assert [trial.reward for trial in trials] == [None, None]
    assert "environment/notes.md" in trials[0].error
    assert "data.txt" not in trials[0].error


@pytest.mark.parametrize("script", [result({"reward": 1}), "os.kill(os.getpid(), signal.SIGKILL)"], ids=["0", "killed"])
@pytest.mark.parametrize("reachable", [True, False], ids=["", "Modal is unreachable"])
async def test_a_sandbox_that_harbor_forgot_is_stopped_whatever_the_outcome(run, forgotten, script, reachable):
    forgotten.reachable = reachable

    if "SIGKILL" in script:
        with pytest.raises(TransientError, match="Harbor stopped"):
            await run("folder.mkdir(parents=True)\n" + script, environment="modal")
    else:
        assert [trial.reward for trial in await run(script, environment="modal")] == [1, 1]

    assert forgotten.running is not reachable


@pytest.mark.parametrize(
    ("agent", "steps", "usage"),
    [
        (SPENT, None, Usage(500, 90, 0.5)),
        (spent(500, 90, None), None, Usage(500, 90, None)),
        (spent(500, 90, 0), None, Usage(500, 90, None)),
        (spent(0, 0, 0), None, Usage(0, 0, 0)),
        (spent(None, None, None), None, None),
        (None, [SPENT, spent(20, 10, 0.25)], Usage(520, 100, 0.75)),
        (None, [SPENT, spent(20, 10, None)], Usage(520, 100, None)),
        (None, [SPENT, spent(20, 10, 0)], Usage(520, 100, None)),
        (None, [SPENT, spent(None, None, None)], None),
    ],
    ids=[
        "all",
        "no cost",
        "a price that the solver does not know",
        "no tokens",
        "nothing",
        "steps",
        "steps, one without a cost",
        "steps, one without a known price",
        "steps, one without anything",
    ],
)
async def test_a_trial_says_what_its_solver_spent_as_far_as_harbor_knows(run, agent, steps, usage):
    for trial in await run(result({"reward": 1}, agent=agent, steps=steps)):
        assert trial.usage == usage


@pytest.mark.parametrize(
    ("agent", "steps", "cost"),
    [
        (spent(500_000, 90_000, None, cached=400_000), None, 1.3),
        (spent(500_000, 90_000, 0, cached=400_000), None, 1.3),
        (spent(500_000, 90_000, 0.5, cached=400_000), None, 0.5),
        (spent(500_000, 90_000, None), None, None),
        (spent(1_000, 90_000, None, cached=400_000), None, None),
        (None, [SPENT, spent(500_000, 90_000, None, cached=400_000)], 1.8),
    ],
    ids=[
        "no cost",
        "a cost of 0",
        "a cost",
        "no number of cached tokens",
        "more cached than input tokens",
        "steps, one without a cost",
    ],
)
async def test_a_price_gives_the_cost_that_harbor_does_not_know(run, agent, steps, cost):
    prices = {"some/model": {"input": 2, "cached_input": 0.5, "output": 10}}
    for trial in await run(result({"reward": 1}, agent=agent, steps=steps), prices=prices):
        assert trial.usage.cost_usd == pytest.approx(cost)


@pytest.mark.parametrize("cached", [{}, {"cached_input": -1}, {"cached_input": math.nan}], ids=["none", "-1", "nan"])
def test_a_price_without_three_numbers_that_can_work_is_refused_before_a_trial(cached):
    with pytest.raises(SettingsError, match="cached_input"):
        HarborRunner(prices={"some/model": {"input": 2, "output": 10, **cached}})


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
    [
        ("agent.timeout_sec = 60\n", None),
        ("", 600),
        ("[[steps]]\nagent.timeout_sec = 60\n[[steps]]\nagent.timeout_sec = 90\n", None),
        ("[[steps]]\nagent.timeout_sec = 60\n[[steps]]\n", 600),
        ("agent.timeout_sec = 60\n[[steps]]\nagent.timeout_sec = 90\n[[steps]]\n", None),
    ],
    ids=["task", "none", "every step", "one of two steps", "task and one step"],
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
