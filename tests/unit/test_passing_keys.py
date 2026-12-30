"""Keys that an agent gets in its sandbox, or the trial runner gets, with `pass_env`."""

import json
import os
from dataclasses import replace

import pytest

from minicomb import Agent, Rubric, check, open_sandbox, step
from minicomb.engine.runner import check_run, run_pipeline
from minicomb.errors import MinicombError, SettingsError
from minicomb.harbor import Trial, solve
from minicomb.protocols import ReplyEvent
from minicomb.settings import ServiceSettings
from tests.support.fakes import FakeHarness
from tests.support.world import KEY, score, write_files

NAME = "MINICOMB_TEST_TOKEN"
TOKEN = "tok-0123456789-abcdef"
LOOK = f'echo "${{{NAME}-none}}"'


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv(NAME, TOKEN)


class LookingHarness(FakeHarness):
    """Its agents have in `seen.txt` what the variable is for them."""

    run = f"{LOOK} > seen.txt\n{FakeHarness.run}"


LOOKS = f"{__name__}:LookingHarness"


async def test_only_the_agent_that_a_key_is_passed_to_has_it(world):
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

    def agent(reply):
        seen[reply.agent] = reply.read("seen.txt").strip()

    world.agent("deployer", agent, harness=LOOKS, pass_env=[NAME])
    world.agent("reviewer", agent, harness=LOOKS)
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
        await Agent("deployer").session(ws).say(f"Deploy it with {TOKEN}.")
        await Agent("deployer").work(ws, "Deploy it again.", until=[deployed], attempts=1)

    world.agent("deployer", lambda reply: f"I used {reply.read('seen.txt')}", harness=LOOKS, pass_env=[NAME])
    item = await world.run_one(pipeline, on_event=shown.append)

    assert item.status == "rejected", item.reason
    assert item.files == {"seen.txt": "[secret]\n"}
    written = {path: path.read_text() for path in world.out.rglob("*") if path.is_file()}
    assert [path for path, text in written.items() if TOKEN in text] == []
    assert TOKEN not in str(shown)
    assert "I used [secret]" in "".join(event.data["text"] for event in shown if event.kind == "text")


class FailingHarness(FakeHarness):
    """Its program explains at length why it fails, so that the key lies where the text is cut."""

    run = f"""
        long=$(printf '%0990d' 0)
        [[ $MODEL != told/* ]] || {{ echo "{{\\"fail\\": \\"$long${NAME}\\"}}"; exit; }}
        echo "${NAME}$long" >&2
        exit 3
    """

    async def read(self, output):
        async for line in output:
            yield ReplyEvent("failed", json.loads(line)["fail"])


@pytest.mark.parametrize("agent", ["told", "broken"])
async def test_no_part_of_a_key_is_left_where_an_error_is_cut(world, agent):
    @step
    async def pipeline(ws):
        await Agent(agent).session(ws).say("Deploy it.")

    world.agent(agent, harness=f"{__name__}:FailingHarness", pass_env=[NAME])
    item = await world.run_one(pipeline)

    assert "0" * 900 in item.reason
    assert TOKEN[:4] not in item.reason and TOKEN[-4:] not in item.reason


def as_json(text):
    return [json.dumps(text, ensure_ascii=False), json.dumps(json.dumps(text))]


TELL = """
import json, sys
model, printed = sys.argv[1:]
once = json.dumps(printed, ensure_ascii=False), json.dumps(json.dumps(printed))
print(json.dumps({"model": model, "printed": [printed, *once], printed: None}))
"""


class SessionHarness(FakeHarness):
    """Its agents have a session: what the variable was in the sandbox at each reply."""

    run = f"""python3 -c '{TELL}' "$MODEL" "$({LOOK})" >> "$MEMORY/seen.jsonl"\n{FakeHarness.run}"""
    session = "seen.jsonl"


async def test_the_record_has_the_session_of_each_agent_without_keys(world, monkeypatch):
    token = 'tok-"01234\n\\56789"-é'
    monkeypatch.setenv(NAME, token)

    @step
    async def pipeline(ws):
        good = Rubric(Agent("judge"), {"clear": "A child can follow it."})
        await Agent("deployer").work(ws, "Deploy it.", until=[good])

    harness = f"{__name__}:SessionHarness"
    world.agent("deployer", lambda reply: "Deployed.", harness=harness, pass_env=[NAME])
    world.agent("judge", [{"clear": score(0)}, {"clear": score(1, ("page.md", "It rains."))}], harness=harness)
    item = await world.run_one(pipeline, {"page.md": "It rains."})

    assert item.status == "done", item.reason
    sessions = sorted(world.out.glob("items/item/calls/*/sessions/*"))
    assert [path.name for path in sessions] == ["01-deployer.jsonl", "02-judge.jsonl", "03-judge.jsonl"]
    deployer, judge, _ = [[json.loads(line) for line in path.read_text().splitlines()] for path in sessions]
    hidden, none = "[secret]", "none"
    assert deployer == [{"model": "deployer/1", "printed": [hidden, *as_json(hidden)], hidden: None}] * 2
    assert judge == [{"model": "judge/1", "printed": [none, *as_json(none)], none: None}]


async def test_a_session_is_there_when_the_item_fails_after_the_reply(world):
    @check
    def broken(ws):
        raise RuntimeError("the check is broken")

    @step
    async def pipeline(ws):
        await Agent("deployer").work(ws, "Deploy it.", until=[broken])

    world.agent("deployer", lambda reply: "Deployed.", harness=f"{__name__}:SessionHarness", pass_env=[NAME])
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

    world.agent("deployer", lambda reply: seen.append(reply.read("seen.txt").strip()), harness=LOOKS, pass_env=[NAME])
    await world.run_one(pipeline)

    assert seen == [TOKEN], "the record would not know the new value, so it could not replace it"


@pytest.mark.parametrize("table", ["agent.deployer", "service.harbor"])
async def test_a_run_does_not_start_while_a_key_is_missing(world, monkeypatch, table):
    @step
    async def pipeline(ws):
        pass

    settings = replace(world.settings, services={"harbor": ServiceSettings("harbor", pass_env=[NAME])})
    if table != "service.harbor":
        world.agent("deployer", pass_env=[NAME])
        settings = world.settings
    monkeypatch.delenv(NAME)

    with pytest.raises(SettingsError, match=rf"{table}: .*{NAME}"):
        await check_run(pipeline, None, settings)
    with pytest.raises(SettingsError, match=rf"{table}: .*{NAME}"):
        await run_pipeline(pipeline, None, world.out, settings)
    assert not world.out.exists()


@pytest.mark.parametrize("setting", [{"pass_env": [NAME]}, {"env": {"BIRDS_REGION": "north"}}])
async def test_a_solver_with_what_only_an_agent_can_have_is_an_error_before_the_run(world, setting):
    @step
    async def pipeline(ws):
        await solve(ws, Agent("solver"), times=1)

    world.agent("solver", **setting)

    with pytest.raises(SettingsError, match=r"agent\.solver: it cannot have `env`, `pass_env` or `privileged`"):
        await world.run_one(pipeline)


@pytest.fixture
def telling(monkeypatch):
    monkeypatch.setattr("minicomb.harbor._runner_class", lambda: TellingTrials)


class TellingTrials:
    """A trial runner whose trials write down every key that it has."""

    def __init__(self, *, env):
        self._env = env

    def check(self, *_): ...

    async def run(self, task, solver, endpoint, *, times, out, forget, on_ended):
        told = f"{self._env[NAME]} and {endpoint.key}"
        write_files(out, {"trial/agent.log": told})
        if (task / "broken").exists():
            raise MinicombError("Harbor broke off")
        if (task / "locked").exists():
            (out / "trial").chmod(0)
        return [Trial(None, out / "trial", told)] * times


async def solve_with_keys(world, file: str):
    """The outcome of a `solve` by `TellingTrials`, for a task that has `file`."""

    @step
    async def pipeline(ws):
        await ws.write(file, "")
        await solve(ws, Agent("solver"), times=1, allow_fewer=True)

    world.agent("solver")
    settings = replace(world.settings, services={"harbor": ServiceSettings("harbor", pass_env=[NAME])})
    await run_pipeline(pipeline, None, world.out, settings)
    [item] = world.outcomes().values()
    return item


async def test_the_keys_are_gone_from_the_files_of_trials_that_broke_off(world, telling):
    item = await solve_with_keys(world, "broken")

    assert "Harbor broke off" in item.reason
    [log] = world.out.rglob("agent.log")
    assert log.read_text() == "[secret] and [secret]"


@pytest.mark.skipif(os.geteuid() == 0, reason="root may read every file")
async def test_an_item_fails_if_a_key_may_be_left_in_a_folder_that_cannot_be_read(world, telling):
    item = await solve_with_keys(world, "locked")  # As a folder of root, which Docker leaves when Harbor is killed.

    [folder] = world.out.glob("services/harbor/*/jobs/*/trial")
    folder.chmod(0o700)
    assert item.status == "failed"
    assert f"{folder.parents[2]} may still hold a key" in item.reason


async def test_the_keys_that_trials_got_are_gone_from_what_a_pipeline_and_the_record_get(world, telling, monkeypatch):
    later = "tok-9876543210-fedcba"

    @step
    async def pipeline(ws):
        monkeypatch.setenv(NAME, later)  # The record would not know this one.
        trials = await solve(ws, Agent("solver"), times=1, allow_fewer=True)
        await ws.write("told.txt", trials.trials[0].error)
        return await trials.logs.read("trial-1/agent.log")

    world.agent("solver")
    settings = replace(world.settings, services={"harbor": ServiceSettings("harbor", pass_env=[NAME])})
    await run_pipeline(pipeline, None, world.out, settings)

    [item] = world.outcomes().values()
    assert item.value == "[secret] and [secret]", item.reason
    assert item.files == {"told.txt": "[secret] and [secret]"}
    written = [path for path in world.out.rglob("*") if path.is_file()]
    assert "agent.log" in {path.name for path in written}
    assert not [path for path in written if any(key in path.read_text() for key in (TOKEN, KEY, later))]
