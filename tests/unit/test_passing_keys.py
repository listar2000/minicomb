"""Keys that an agent gets in its sandbox, or the trial runner gets, with `pass_env`."""

import json
from dataclasses import replace
from typing import Any

import pytest

from minicomb import Agent, Rubric, check, open_sandbox, step
from minicomb.engine.record import open_record
from minicomb.engine.runner import check_run, run_pipeline
from minicomb.errors import SettingsError
from minicomb.harbor import solve
from minicomb.protocols import Trial
from minicomb.settings import TrialSettings
from tests.support.fakes import FakeHarness
from tests.support.world import KEY, score, write_files

NAME = "MINICOMB_TEST_TOKEN"
TOKEN = "tok-0123456789-abcdef"
LOOK = f'echo "${{{NAME}-none}}"'


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv(NAME, TOKEN)


async def test_a_key_is_only_in_the_sandbox_of_the_agent_that_it_is_passed_to(world):
    seen = {}

    async def look(who, sandbox):
        seen[who] = (await sandbox.exec(LOOK)).stdout.strip()

    @check
    async def checked(ws):
        async with open_sandbox() as sandbox:
            await look("check", sandbox)

    @step
    async def pipeline(ws):
        await Agent("deployer").work(ws, "Deploy it.", until=[checked])
        await Agent("reviewer").work(ws, "Review it.")
        async with open_sandbox() as sandbox:
            await look("step", sandbox)

    world.agent("deployer", lambda turn: look("deployer", world.sandboxes[-1]), pass_env=[NAME])
    world.agent("reviewer", lambda turn: look("reviewer", world.sandboxes[-1]))
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    assert seen == {"deployer": TOKEN, "check": "none", "reviewer": "none", "step": "none"}


async def test_a_key_that_an_agent_got_is_never_written_to_the_record(world):
    shown = []

    @check
    def deployed(ws):
        yield f"it says {TOKEN}"

    @step
    async def pipeline(ws):
        await Agent("deployer").chat(ws).say(f"Deploy it with {TOKEN}.")
        await Agent("deployer").work(ws, "Deploy it again.", until=[deployed], attempts=1)

    async def deployer(turn):
        ran = await world.sandboxes[-1].exec(f"{LOOK} | tee {NAME}.txt", cwd="/workspace")
        return f"I used {ran.stdout}"

    world.agent("deployer", deployer, pass_env=[NAME])
    item = await world.run_one(pipeline, on_event=shown.append)

    assert item.status == "rejected", item.reason
    assert item.files == {}
    written = {path: path.read_text() for path in world.out.rglob("*") if path.is_file()}
    assert [path for path, text in written.items() if TOKEN in text] == []
    assert "[secret]\n" in [text for path, text in written.items() if path.name == f"{NAME}.txt"]
    assert TOKEN not in str(shown)
    assert "I used [secret]" in "".join(event.data["text"] for event in shown if event.kind == "text")


def as_json(text):
    return [json.dumps(text, ensure_ascii=False), json.dumps(json.dumps(text))]


class SessionHarness(FakeHarness):
    """Its agents have a session: what the variable was in the sandbox at each turn."""

    async def open(self, sandbox, agent, endpoint):
        chat: Any = await super().open(sandbox, agent, endpoint)
        entries = []

        async def read_session():
            printed = (await sandbox.exec(LOOK)).stdout
            entries.append({"agent": agent.name, "printed": [printed, *as_json(printed)], printed: None})
            return entries

        chat.read_session = read_session
        return chat


async def test_the_record_has_the_session_of_each_agent_without_keys(world, monkeypatch):
    token = 'tok-"01234\n\\56789"-é'
    monkeypatch.setenv(NAME, token)

    @step
    async def pipeline(ws):
        good = Rubric(Agent("judge"), {"clear": "A child can follow it."})
        await Agent("deployer").work(ws, "Deploy it.", until=[good])

    harness = f"{__name__}:SessionHarness"
    world.agent("deployer", lambda turn: "Deployed.", harness=harness, pass_env=[NAME])
    world.agent("judge", [{"clear": score(0)}, {"clear": score(1, ("page.md", "It rains."))}], harness=harness)
    item = await world.run_one(pipeline, {"page.md": "It rains."})

    assert item.status == "done", item.reason
    (call,) = open_record(world.out).item("item").calls
    assert [path.name for path in call.sessions] == ["01-deployer.jsonl", "02-judge.jsonl", "03-judge.jsonl"]
    deployer, judge, _ = [[json.loads(line) for line in path.read_text().splitlines()] for path in call.sessions]
    hidden, none = "[secret]\n", "none\n"
    assert deployer == [{"agent": "deployer", "printed": [hidden, *as_json(hidden)], hidden: None}] * 2
    assert judge == [{"agent": "judge", "printed": [none, *as_json(none)], none: None}]


async def test_a_session_is_there_when_the_item_fails_after_the_turn(world):
    @check
    def broken(ws):
        raise RuntimeError("the check is broken")

    @step
    async def pipeline(ws):
        await Agent("deployer").work(ws, "Deploy it.", until=[broken])

    world.agent("deployer", lambda turn: "Deployed.", harness=f"{__name__}:SessionHarness", pass_env=[NAME])
    item = await world.run_one(pipeline)

    assert item.status == "failed"
    (session,) = world.out.glob("items/item/calls/*/sessions/*")
    assert "[secret]" in session.read_text()


async def test_a_variable_that_changes_during_the_run_does_not_reach_the_agent(world, monkeypatch):
    seen = []

    @step
    async def pipeline(ws):
        monkeypatch.setenv(NAME, "tok-9876543210-fedcba")
        await Agent("deployer").work(ws, "Deploy it.")

    async def deployer(turn):
        seen.append((await world.sandboxes[-1].exec(LOOK)).stdout.strip())

    world.agent("deployer", deployer, pass_env=[NAME])
    await world.run_one(pipeline)

    assert seen == [TOKEN], "the record would not know the new value, so it could not replace it"


@pytest.mark.parametrize("table", ["agent.deployer", "trials"])
async def test_a_run_does_not_start_while_a_key_is_missing(world, monkeypatch, table):
    @step
    async def pipeline(ws):
        pass

    settings = replace(world.settings, trials=TrialSettings(pass_env=[NAME]))
    if table != "trials":
        world.agent("deployer", pass_env=[NAME])
        settings = world.settings
    monkeypatch.delenv(NAME)

    with pytest.raises(SettingsError, match=rf"{table}: .*{NAME}"):
        check_run(pipeline, None, settings)
    with pytest.raises(SettingsError, match=rf"{table}: .*{NAME}"):
        await run_pipeline(pipeline, None, world.out, settings)
    assert not world.out.exists()


async def test_a_solver_with_a_key_is_an_error_before_any_trial(world):
    @step
    async def pipeline(ws):
        await solve(ws, Agent("solver"), times=1)

    world.agent("solver", pass_env=[NAME])
    item = await world.run_one(pipeline)

    assert item.status == "failed"
    assert "agent.solver: a solver cannot have `pass_env`" in item.reason
    assert world.trial_runs == []


class TellingTrials:
    """A trial runner whose trials write down every key that it has."""

    def __init__(self, *, env):
        self._env = env

    async def run(self, task, solver, endpoint, *, times, out):
        told = f"{self._env[NAME]} and {endpoint.key}"
        write_files(out, {"a-locked.log": "", "trial/agent.log": told, "z.log": told})
        (out / "a-locked.log").chmod(0)  # As a file of root is, which Docker leaves when Harbor is killed.
        return [Trial(None, out / "trial", told)] * times


async def test_the_keys_that_trials_got_are_gone_from_what_a_pipeline_and_the_record_get(world, monkeypatch):
    later = "tok-9876543210-fedcba"

    @step
    async def pipeline(ws):
        monkeypatch.setenv(NAME, later)  # The record would not know this one.
        trials = await solve(ws, Agent("solver"), times=1, allow_fewer=True)
        ws.write("told.txt", trials.trials[0].error)
        return trials.logs.read("trial-1/agent.log")

    world.agent("solver")
    settings = replace(world.settings, trials=TrialSettings(f"{__name__}:TellingTrials", pass_env=[NAME]))
    await run_pipeline(pipeline, None, world.out, settings)

    [item] = world.outcomes().values()
    assert item.value == "[secret] and [secret]", item.reason
    assert item.files == {"told.txt": "[secret] and [secret]"}
    written = [path for path in world.out.rglob("*") if path.is_file() and path.name != "a-locked.log"]
    assert {"agent.log", "z.log"} <= {path.name for path in written}
    assert not [path for path in written if any(key in path.read_text() for key in (TOKEN, KEY, later))]
