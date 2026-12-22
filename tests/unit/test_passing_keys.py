"""Keys that an agent gets in its sandbox, with `pass_env`."""

import pytest

from minicomb import Agent, check, open_sandbox, step
from minicomb.engine.runner import check_run
from minicomb.errors import SettingsError
from minicomb.harbor import solve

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


async def test_a_run_does_not_start_while_a_key_for_an_agent_is_missing(world, monkeypatch):
    @step
    async def pipeline(ws):
        pass

    world.agent("deployer", pass_env=[NAME])
    monkeypatch.delenv(NAME)

    with pytest.raises(SettingsError, match=rf"agent\.deployer: .*{NAME}"):
        check_run(pipeline, None, world.settings)
    with pytest.raises(SettingsError, match=rf"agent\.deployer: .*{NAME}"):
        await world.run_one(pipeline)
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
