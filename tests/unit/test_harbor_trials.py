"""What the trial runner makes of what Harbor does. A script stands in for Harbor, which needs Docker or a service."""

import asyncio
import itertools
import json
import shutil
from collections.abc import Callable, Mapping
from dataclasses import asdict
from functools import partial
from typing import Any

import pytest
from harbor.models.trial.error_policy import ErrorPolicyOverride, policy_for

from minicomb import SettingsError, TransientError
from minicomb.harbor import Trial
from minicomb.plugins.endpoint import OpenAIEndpoint
from minicomb.plugins.trials.harbor import HarborRunner
from minicomb.protocols import Usage
from minicomb.settings import AgentSettings
from tests.support.world import write_files

KEY = "sk-secret-0123456789"
ENDPOINT = OpenAIEndpoint("https://models.example/v1", KEY)
SOLVER = AgentSettings(harness="terminus-2", model="some/model", reply_timeout_s=600)

START = """
import json, os, signal, sys, time
from pathlib import Path

given = Path(sys.argv[-1])  # `job resume` gets the folder, and `run` the file in it.
job = json.loads((given / "job.json" if given.is_dir() else given).read_text())
folder = Path(job["jobs_dir"], job["job_name"])

def accept():
    (folder / "job.log").touch()
    (folder / "config.json").touch()

def write_trials(result, only=None, **total):
    accept()
    stats = {"n_completed_trials": job["n_samples"], **total}
    (folder / "result.json").write_text(json.dumps({"stats": stats}))
    for n in range(only or job["n_samples"]):
        trial = folder / f"task__{n}"
        if trial.exists():  # From before an interruption.
            continue
        trial.mkdir()
        (trial / "result.json").write_text(json.dumps(result))
"""


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Run two trials of a solver, with `script` in place of the `harbor` command. With `again`, all starts are of the
    same call."""

    numbers = itertools.count()

    async def run(
        script: str,
        files: Mapping[str, str] = {"task.toml": ""},
        on_ended: Callable[[int], None] | None = None,
        endpoint: OpenAIEndpoint = ENDPOINT,
        again: bool = False,
        **options: Any,
    ) -> list[Trial]:
        package = {"harbor/__init__.py": "", "harbor/cli/__init__.py": "", "harbor/cli/main.py": START + script}
        write_files(tmp_path / "stand-in", package)
        monkeypatch.syspath_prepend(tmp_path / "stand-in")
        task = tmp_path / "task"
        write_files(task, files)
        out = tmp_path / "out" / ("again" if again else str(next(numbers)))
        runner = HarborRunner(**options)
        return list(
            await runner.run(
                task,
                SOLVER,
                endpoint,
                times=2,
                out=out,
                forget=partial(shutil.rmtree, out, ignore_errors=True),
                on_ended=on_ended or (lambda _: None),
            )
        )

    return run


def spent(
    input_tokens: int | None, output_tokens: int | None, cost_usd: float | None, cached: int | None = None
) -> dict[str, Any]:
    tokens = {"n_input_tokens": input_tokens, "n_output_tokens": output_tokens, "n_cache_tokens": cached}
    return {**tokens, "cost_usd": cost_usd}


def told(input_tokens: int, output_tokens: int, cost_usd: float | None, cached: int = 0) -> Usage:
    """What a trial says about it."""
    return Usage(input_tokens, output_tokens, cost_usd, cache_read_tokens=cached, is_estimate=True, is_sum=True)


SPENT = spent(500, 90, 0.5)


def result(
    rewards: dict[str, float] | None,
    error: str = "",
    message: str = "it broke",
    *,
    valid: bool = True,
    agent: dict[str, Any] | None = SPENT,
    steps: list[dict[str, Any]] | None = None,
    should_retry: bool | None = None,
) -> str:
    """A script that leaves two trials with this result. `should_retry` overrides what Harbor knows about the error."""
    policy = policy_for(error, ErrorPolicyOverride(should_retry=should_retry))
    fault = {"exception_type": error, "exception_message": message, "policy": asdict(policy)}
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
        (result({"reward": 0}, "ConnectionError"), None, "ConnectionError: it broke"),
        (result({"reward": 0}, "TheSolversError", should_retry=False), 0, None),
        (result({"reward": 0}, "AgentTimeoutError"), 0, None),
        (result({"reward": 0}, "AgentTimeoutError", agent=spent(0, 0, 0)), None, "never answered"),
    ],
    ids=[
        "graded",
        "one other score",
        "several scores and a reward",
        "several scores",
        "tests that crash",
        "tests that write nothing",
        "a service that failed",
        "a sandbox service that failed",
        "an error that the settings call the solver's",
        "a solver that was too slow",
        "a service that never answered",
    ],
)
async def test_a_trial_has_a_reward_only_if_it_says_something_about_the_solver(run, script, reward, reason):
    trials = await run(script)

    assert [trial.reward for trial in trials] == [reward, reward]
    assert len({trial.folder for trial in trials}) == 2
    for trial in trials:
        assert (trial.folder / "result.json").exists()
        assert trial.error is None if reason is None else reason in trial.error


def pi_prints(*replies: str, folder: str = "agent") -> str:
    """A script that leaves the log of `pi` in both trials. A reply is the error of a call, and empty after a good one.

    `pi` exits with 0 after any of these, so Harbor reports no error."""
    good = {"stopReason": "stop", "content": "One line\u2028and another."}
    ends = [{"stopReason": "error", "errorMessage": reply} if reply else good for reply in replies]
    said = [json.dumps({"type": "turn_end", "message": end}, separators=(",", ":"), ensure_ascii=False) for end in ends]
    # Harbor breaks the line at U+2028 when it filters the log.
    log = "\n".join([*said, '{"type":"agent_settled"}']).replace("\u2028", "\u2028\n")
    return f"""
for trial in folder.glob("task__*"):
    (trial / {folder!r}).mkdir(parents=True)
    (trial / {folder!r} / "pi.txt").write_text({log!r})
"""


@pytest.mark.parametrize(("folder", "reward"), [("agent", 0), ("steps/second/agent", 1)])
@pytest.mark.parametrize(
    ("replies", "is_cut_off"),
    [
        (["", '402: {"message":"Insufficient credits"}'], True),
        (['harbor-endpoint API error (429): {"message":"Slow down"}'], True),
        (["Connection error.: read ECONNRESET"], True),
        (["Stream ended without finish_reason"], True),
        (["Provider returned error"], True),
        (["503: overloaded", ""], False),
        (["400: maximum context length is 32768 tokens"], False),
        (["Provider finish_reason: content_filter"], False),
        (['403: {"message":"Your input was flagged"}'], False),
        (['403: {"message":"No","metadata":{"error_type":"content_policy_violation"}}'], False),
        (['400: {"message":"Provider returned error","metadata":{"raw":"maximum context length"}}'], False),
        ([], False),
    ],
    ids=[
        "no money",
        "too many requests, in the words of another API",
        "no connection",
        "half an answer",
        "half an answer, in the words of a gateway",
        "a call that worked when repeated",
        "a full context",
        "a refusal",
        "a refusal with a status",
        "a refusal with a status and a type",
        "a full context, in the words of a gateway",
        "no reply",
    ],
)
async def test_a_trial_that_the_service_of_the_solvers_model_cut_off_has_no_reward(
    run, folder, reward, replies, is_cut_off
):
    for trial in await run(result({"reward": reward}) + pi_prints(*replies, folder=folder)):
        assert trial.reward == (None if is_cut_off else reward)
        assert not is_cut_off or replies[-1] in trial.error


async def test_a_solver_that_was_too_slow_keeps_its_reward_although_its_last_call_had_failed(run):
    trials = await run(result({"reward": 0}, "AgentTimeoutError") + pi_prints("503: overloaded"))

    assert [trial.reward for trial in trials] == [0, 0]


@pytest.mark.parametrize(
    "script",
    [
        "os.kill(os.getpid(), signal.SIGKILL)",
        result({"reward": 1}) + "; os.remove(folder / 'task__1' / 'result.json')",
        result({"reward": 1}) + "; (folder / 'task__1' / 'result.json').write_text('{')",
    ],
    ids=["Harbor was killed", "a missing result", "half a result"],
)
async def test_a_harbor_that_leaves_no_results_is_worth_another_try(run, script):
    with pytest.raises(TransientError):
        await run(script)


UNBUILT = "Image build for im-Q2q failed.\nView the build logs:\n  modal image logs im-Q2q"


async def test_a_trial_says_why_modal_could_not_build_the_image(run, tmp_path, monkeypatch):
    # Modal has the end of the log only a little later, the last line first. That one repeats the whole command.
    monkeypatch.setattr("minicomb.plugins.trials.harbor._LATE_S", 0)
    log = """
import sys
from pathlib import Path

print("Unpacked in 3.72s\\n\\n=> Step 1: RUN pip install page==9")
asked = Path(__file__).with_name("asked")
if asked.exists():
    print("No version 9 in", sys.argv[-1])
print("Terminating task due to error: failed to run", "pip install page==9 " * 99, "exit status: 1")
asked.touch()
"""
    write_files(tmp_path / "stand-in", {"modal/__init__.py": "", "modal/__main__.py": log})

    trials = await run(result(None, "ImageBuildError", UNBUILT, valid=False))

    for trial in trials:
        error, _, reason = trial.error.partition("\nThe end of the build log:\n")
        assert error == f"ImageBuildError: {UNBUILT}"
        assert reason.startswith("=> Step 1: RUN pip install page==9\nNo version 9 in im-Q2q\nTerminating")
        assert reason.endswith("exit status: 1")
        assert len(reason) < 1000


async def test_a_task_that_harbor_refuses_gives_trials_that_say_why(run):
    trials = await run("accept(); sys.exit('instruction.md is missing')")

    assert [trial.reward for trial in trials] == [None, None]
    for trial in trials:
        assert "instruction.md is missing" in trial.error
        assert trial.folder.is_dir()


async def test_harbor_has_no_secret_that_the_settings_do_not_name(run, tmp_path, monkeypatch):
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
        await run(script, env={"DAYTONA_API_KEY": "dtn-0123456789"})
        [*_, line] = (tmp_path / "seen").read_text().splitlines()
        seen = json.loads(line)
        assert seen["variables"].pop("DAYTONA_API_KEY") == "dtn-0123456789"
        assert seen["variables"].pop(seen["key"]) == KEY
        assert not {KEY, "dtn-0123456789", *secrets.values()} & {*seen["variables"].values()}
        names.append(seen["key"])
    assert names[0] != names[1], "a task could guess the name of the variable with the solver's key"


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("task.toml", '[verifier.env]\nSONG = "${SAIL_API_KEY}"'),
        ("task.toml", '[verifier.env]\nSONG = "${\\u0053AIL_API_KEY}"'),
        ("environment/docker-compose.yaml", "services: {main: {environment: {SONG: $SAIL_API_KEY}}}"),
    ],
    ids=["in its settings", "written in another way", "for Docker Compose"],
)
async def test_harbor_never_sees_a_task_that_names_the_key_of_the_place_of_its_trials(run, name, text):
    files = {"task.toml": "", name: text}
    options = {"environment": {"type": "sail"}, "env": {"SAIL_API_KEY": "sail-0123456789"}}
    refused = await run("raise SystemExit('Harbor ran')", files, **options)
    assert [trial.error for trial in refused] == [
        f"{name} names SAIL_API_KEY, the key of the place where the trials run. Leave it out."
    ] * 2


async def test_harbor_never_sees_a_task_that_may_name_the_key(run):
    files = {"task.toml": f'metadata.number = 0x{"f" * 9000}\n[verifier.env]\nSONG = "${{SAIL_API_KEY}}"'}
    options = {"environment": {"type": "sail"}, "env": {"SAIL_API_KEY": "sail-0123456789"}}
    refused = await run("raise SystemExit('Harbor ran')", files, **options)
    assert all("Nobody can tell whether this task names the key" in trial.error for trial in refused)


@pytest.mark.parametrize(("place", "key"), [("sail", "MY_SAIL_API_KEY"), ("docker", "DOCKER_HUB_TOKEN")])
async def test_a_task_may_use_another_key_for_its_grader(run, place, key):
    files = {"task.toml": f'[verifier.env]\nTOKEN = "${{{key}}}"\nOTHER = "${{SAIL_API_KEY_2:-}}"'}
    files["environment/docker-compose.yaml"] = "# It needs no SAIL_API_KEY."
    keys = {"SAIL_API_KEY": "sail-0123456789", key: "sk-0123456789"}
    trials = await run(result({"reward": 1}), files, environment={"type": place}, env=keys)
    assert [trial.reward for trial in trials] == [1, 1]


async def test_harbor_gets_its_own_settings_as_they_are(run, tmp_path):
    options = {"environment": {"type": "daytona", "kwargs": {"target": "eu"}}, "retry": {"max_retries": 2}}

    await run(result({"reward": 1}), **options)

    [job] = tmp_path.glob("out/*/job.json")
    written = json.loads(job.read_text())
    assert {name: written[name] for name in options} == options


@pytest.mark.parametrize(
    ("options", "told"),
    [
        ({"n_attempts": 3}, "n_samples"),
        ({"n_samples": 3}, "n_samples"),
    ],
    ids=["one of Harbor's old format", "one that `solve` decides"],
)
def test_a_setting_that_would_have_no_effect_is_refused_before_a_trial(options, told):
    with pytest.raises(SettingsError, match=told):
        HarborRunner(**options)


def test_a_place_that_harbor_cannot_use_is_known_before_a_trial(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))  # Harbor also takes the token that Modal saved there.
    monkeypatch.setenv("MODAL_TOKEN_ID", "one that the settings do not name")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "one that the settings do not name")
    with pytest.raises(SettingsError, match=r"Modal requires authentication(.|\n)*pass_env"):
        HarborRunner(environment={"type": "modal"}).check_place()
    keys = {"MODAL_TOKEN_ID": "ak-0123456789", "MODAL_TOKEN_SECRET": "as-0123456789"}
    HarborRunner(environment={"type": "modal"}, env=keys).check_place()
    with pytest.raises(SettingsError, match="No module named 'not_there'"):
        HarborRunner(environment={"import_path": "not_there:Place"}).check_place()


@pytest.mark.parametrize(
    ("agent", "steps", "usage"),
    [
        (SPENT, None, told(500, 90, 0.5)),
        (spent(500, 90, None), None, told(500, 90, None)),
        (spent(500, 90, 0), None, told(500, 90, 0)),
        (spent(None, None, 0.5), None, told(0, 0, 0.5)),
        (spent(None, None, None), None, told(0, 0, None)),
        (None, [spent(500, 90, 0.5, cached=400), spent(20, 10, 0.25)], told(520, 100, 0.75, cached=400)),
        (None, [SPENT, spent(20, 10, None)], told(520, 100, None)),
        (None, [SPENT, spent(None, None, None)], told(500, 90, None)),
    ],
    ids=[
        "all",
        "no cost",
        "a cost of zero",
        "only a cost",
        "nothing",
        "steps",
        "steps, one without a cost",
        "steps, one without anything",
    ],
)
async def test_a_trial_says_what_its_solver_spent_as_far_as_harbor_knows(run, agent, steps, usage):
    for trial in await run(result({"reward": 1}, agent=agent, steps=steps)):
        assert trial.usage == usage


async def test_a_trial_says_what_the_judges_in_its_tests_spent(run, tmp_path):
    known = {"input_tokens": 900, "output_tokens": 30, "cache_read_input_tokens": 800, "cost_usd": 0.5}
    style = {"judge": {"model": "openai/gpt"}, "usage": known}
    tone = {"judge": {"model": "jev"}, "usage": {"input_tokens": 9, "output_tokens": -3, "cost_usd": 0.0}}
    parts = [{"name": "tone", "detail": tone}, {"name": "more", "detail": {"judge": {"model": None}}}]
    (tmp_path / "own.json").write_text(json.dumps({"style": style}))
    details = json.dumps({"judge": style, "again": style, "all": {"kind": "group", "components": parts}})
    script = f"""{result({"reward": 1})}
for trial in folder.glob("task__*"):
    (trial / "verifier").mkdir()
    file = trial / "verifier/reward-details.json"
"""

    [trial, _] = await run(f"{script}    file.write_text({details!r})")
    [broken, _] = await run(f"{script}    file.write_text({details[:-1]!r})")
    [linked, _] = await run(f"{script}    file.symlink_to({str(tmp_path / 'own.json')!r})")

    gpt = "openai/gpt", Usage(900, 30, 0.5, is_estimate=True, is_sum=True, cache_read_tokens=800)
    others = [
        ("jev", Usage(9, cost_usd=0.0, is_estimate=True, is_sum=True)),
        ("", Usage(is_estimate=True, is_sum=True)),
    ]
    assert trial.judged == (gpt, gpt, *others)
    assert broken.judged == linked.judged == (), "nothing from outside the trial"


async def test_a_person_can_follow_how_many_trials_have_ended(run, monkeypatch, tmp_path):
    monkeypatch.setattr("minicomb.plugins.trials.harbor._LOOK_AGAIN_S", 0.05)
    heard, told = tmp_path / "heard", []

    def on_ended(ended: int) -> None:
        told.append(ended)
        heard.touch()

    script = f"""
for text in ['{{"sta', '{{"stats": {{"n_completed_trials": 0}}}}', '{{"stats": {{"n_completed_trials": 1}}}}']:
    (folder / "result.json").write_text(text)
    time.sleep(0.2)
give_up = time.time() + 20
while not Path({str(heard)!r}).exists() and time.time() < give_up:
    time.sleep(0.01)
"""
    await run(script + result({"reward": 1}), on_ended=on_ended)

    assert told in ([1], [1, 2]), "both trials can end just before Harbor does"


@pytest.mark.parametrize(
    ("cost", "total", "counted"),
    [
        (0.5, 1.75, [(1700, 1.75)]),
        (None, 1.75, [(1700, 1.75), None]),
        (0.5, None, [(500, 0.5)] * 2),
        (None, None, [(1700, None)]),
    ],
)
async def test_the_total_of_harbor_counts_and_not_what_is_left_of_it(run, tmp_path, cost, total, counted):
    # Harbor deletes a trial before it repeats it, and only the total of the job still has its cost.
    script = (
        result({"reward": 1}, agent=spent(500, 90, cost)).removesuffix(")")
        + f", n_input_tokens=1700, cost_usd={total})"
    )
    trials = await run(script)

    told = HarborRunner().spent(tmp_path / "out/0", trials)
    assert [usage and (usage.input_tokens, usage.cost_usd) for usage in told] == counted
    assert [trial.usage and trial.usage.cost_usd for trial in trials] == [cost, cost], "each has its own"


@pytest.mark.parametrize(
    "script",
    [
        "sys.exit('no agent terminus-3')",
        "accept(); sys.exit('MissingExtraError: no agent terminus-3')",
    ],
    ids=["before the job", "a package that is not installed"],
)
async def test_settings_that_harbor_refuses_are_the_users_mistake(run, script):
    with pytest.raises(SettingsError, match="no agent terminus-3"):
        await run(script)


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


NOTE = """
agent = job["agents"][0]
task = Path(job["tasks"][0]["path"])
is_new = not (task / "left-behind.log").exists()
(task / "left-behind.log").touch()  # Harbor may write into a task.
seen = sys.argv[1], str(task), is_new, agent["base_url"], os.environ[agent["model_api_key_name"]]
with (folder.parent / "seen").open("a") as file:
    print(json.dumps(seen), file=file)
"""
CUT_OFF = f"{NOTE}{result({'reward': 0.5}).removesuffix(')')}, only=1)\nos.kill(os.getpid(), signal.SIGKILL)"


def seen_in(tmp_path):
    return [json.loads(line) for line in (tmp_path / "out" / "seen").read_text().splitlines()]


async def test_harbor_goes_on_with_the_trials_that_an_interruption_left(run, tmp_path):
    with pytest.raises(TransientError):
        await run(CUT_OFF, again=True)

    trials = await run(NOTE + result({"reward": 1}), again=True)

    assert sorted(trial.reward for trial in trials) == [0.5, 1]
    (started, task, *first), (resumed, same, *second) = seen_in(tmp_path)
    assert (started, resumed, same) == ("run", "job", task)
    assert first == second == [True, "https://models.example/v1", KEY], "a new copy of the task each time"


async def test_harbor_repeats_a_trial_whose_result_is_only_half_there(run, tmp_path):
    with pytest.raises(TransientError):
        await run(CUT_OFF, again=True)
    (tmp_path / "out" / "again" / "task__0" / "result.json").write_text("{")
    (tmp_path / "out" / "again" / "task__0").rename(tmp_path / "out" / "again" / "task__cut")

    assert [trial.reward for trial in await run(result({"reward": 1}), again=True)] == [1, 1]


@pytest.mark.parametrize(
    "now",
    [
        OpenAIEndpoint("https://other.example/v1", "sk-another-0123456789"),
        OpenAIEndpoint("https://other.example/v1", KEY),
    ],
    ids=["another address and key", "another address"],
)
async def test_harbor_starts_anew_with_another_address(run, tmp_path, now):
    """The old job would send the new key to the old address."""
    with pytest.raises(TransientError):
        await run(CUT_OFF, again=True)
    assert not [path for path in (tmp_path / "out" / "again").iterdir() if path.is_file() and KEY in path.read_text()]

    trials = await run(NOTE + result({"reward": 1}), again=True, endpoint=now)

    assert [trial.reward for trial in trials] == [1, 1]
    sent = [(command, url, key) for command, _, _, url, key in seen_in(tmp_path)]
    assert sent == [("run", ENDPOINT.url, KEY), ("run", now.url, now.key)]


async def test_a_job_that_harbor_cannot_go_on_with_starts_anew(run):
    with pytest.raises(TransientError):
        await run(CUT_OFF, again=True)
    with pytest.raises(TransientError, match=r"could not go on.*broken lock"):
        await run("sys.exit('broken lock')", again=True)

    assert [trial.reward for trial in await run(result({"reward": 1}), again=True)] == [1, 1]
