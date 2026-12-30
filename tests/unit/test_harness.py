"""How minicomb runs the program that a harness describes."""

import json
from dataclasses import replace

import pytest

from minicomb import Agent, MinicombError, open_sandbox, step
from minicomb.engine.record import open_record
from minicomb.engine.runner import run_pipeline
from minicomb.protocols import TurnEvent
from minicomb.providers import ProviderSettings
from tests.support.world import KEY, KEY_ENV


class Program:
    """A harness for a small script. Each line it prints is an event."""

    install = "echo installed"
    run = ""
    session: str | None = None

    async def read(self, output):
        async for line in output:
            yield TurnEvent(**json.loads(line))


class Repeats(Program):
    """It replies with all that it was given."""

    run = """
        given=$(python3 -c 'import json, sys; print(json.dumps(sys.argv[1:]))' \\
            "$MODEL" "$MODEL_URL" "$MODEL_KEY" "$MODEL_OPTIONS" "$(ls -A "$MEMORY")" "$(cat)" "$(pwd)" "$(env)")
        python3 -c 'import json, sys; print(json.dumps({"kind": "reply", "text": sys.argv[1]}))' "$given"
    """


async def test_a_program_gets_all_it_needs_and_exports_none_of_it(world):
    @step
    async def pipeline(ws):
        return json.loads(await Agent("helper").chat(ws).say("Look\naround."))

    world.agent("helper", harness=f"{__name__}:Repeats", options={"effort": "low"})
    item = await world.run_one(pipeline)

    *given, folder, exported = item.value
    assert given == ["helper/1", "http://fake.invalid", "[secret]", '{"effort": "low"}', "", "Look\naround."]
    assert folder.endswith("/workspace")
    assert "PATH=" in exported
    assert not {"MODEL", "MEMORY"} & {line.split("=")[0].split("_")[0] for line in exported.splitlines()}


class Tells(Program):
    """It replies with what it learns about the service that has the model."""

    run = """
        printf '{"kind": "reply", "text": "%s"}\\n' "$MODEL_PROVIDER, $MODEL_REGION, $BIRDS_REGION"
    """


async def test_a_program_learns_which_service_has_the_model_if_minicomb_knows_it(world):
    @step
    async def pipeline(ws):
        async with open_sandbox() as sandbox:
            elsewhere = (await sandbox.exec('echo "[$BIRDS_REGION]"')).stdout.strip()
        return [await Agent(name).chat(ws).say("Look.") for name in ("knows", "asks")] + [elsewhere]

    world.agent("knows", harness=f"{__name__}:Tells", provider="aws", env={"BIRDS_REGION": "north"})
    world.agent("asks", harness=f"{__name__}:Tells")
    aws = ProviderSettings("aws", use="bedrock", region="eu-west-1", key_env=KEY_ENV).completed()
    settings = replace(world.settings, providers={**world.settings.providers, "aws": aws})
    await run_pipeline(pipeline, None, world.out, settings)

    assert open_record(world.out).item("item").value == ["bedrock, eu-west-1, north", ", , ", "[]"]


async def test_only_the_sandbox_of_an_agent_has_its_program_and_reaches_its_model(world):
    @step
    async def pipeline(ws):
        await Agent("helper").chat(ws).say("Look around.")
        async with open_sandbox():
            pass

    world.agent("helper", harness=f"{__name__}:Repeats")
    await world.run_one(pipeline)

    agents, other = (sandbox.spec for sandbox in world.sandboxes)
    assert "echo installed" in agents.setup
    assert (agents.reachable, other.setup, other.reachable) == (("fake.invalid",), "", ())


@pytest.mark.parametrize(
    ("url", "status"),
    [("https://fake.invalid/v1", "done"), ("http://fake.invalid", "failed"), ("https://fake.invalid:8443", "failed")],
)
async def test_without_a_network_an_agent_needs_a_model_that_https_reaches(world, url, status):
    @step
    async def pipeline(ws):
        await Agent("helper").chat(ws).say("Look around.")

    world.agent("helper", harness=f"{__name__}:Repeats")
    settings = replace(
        world.settings,
        providers={"fake": replace(world.settings.provider("fake"), url=url)},
        sandboxes={"default": replace(world.settings.sandboxes["default"], network=False)},
    )
    await run_pipeline(pipeline, None, world.out, settings)

    item = open_record(world.out).item("item")
    assert item.status == status
    assert ("over HTTPS" in (item.reason or "")) == (status == "failed")


class Remembers(Program):
    """It keeps each message. One with "break" fails the first time, and "wait" and "hang" never end."""

    run = """
        note() { echo "{\\"note\\": \\"$1\\"}" >> "$MEMORY/log-1.jsonl"; }
        message=$(cat)
        note "$message"
        case $message in
            break*)
                if [[ ! -e ../broken ]]; then
                    touch ../broken
                    echo '{"kind": "failed", "text": "the service is busy", "may_pass": true}'
                    exit
                fi
                ;;
            wait | hang)
                if [[ $message == hang ]]; then trap '' INT; else trap 'note interrupted; exit' INT; fi
                sleep 60 &> /dev/null & wait
                ;;
        esac
        echo '{"kind": "reply", "text": "Yes."}'
    """
    session = "log-*.jsonl"


@pytest.mark.parametrize(("message", "noted"), [("wait", ["wait", "interrupted"]), ("hang", ["hang"])])
async def test_a_chat_forgets_a_turn_that_failed_and_remembers_one_that_was_stopped(world, monkeypatch, message, noted):
    monkeypatch.setattr("minicomb.pipeline.harness.STOP_LIMIT_S", 0.5)

    @step
    async def pipeline(ws):
        chat = Agent("helper").chat(ws)
        await chat.say("start")
        await chat.say("break")
        with pytest.raises(MinicombError, match="took longer"):
            await chat.say(message)
        await chat.say("end")

    world.agent("helper", harness=f"{__name__}:Remembers", turn_timeout_s=0.5)
    await world.run_one(pipeline)

    [call] = open_record(world.out).item("item").calls
    [session] = call.sessions
    notes = [json.loads(line)["note"] for line in session.read_text().splitlines()]
    assert notes == ["start", "break", *noted, "end"]


class BreaksOff(Program):
    """It ends without a word, as its message says."""

    run = """
        message=$(cat)
        printf "%s$MODEL_KEY%0990d" 'bad key ' 0 >&2
        [[ -e ../broken ]] || { touch ../broken; eval "$message"; }
        echo '{"kind": "reply", "text": "Yes."}'
    """


async def test_a_program_that_breaks_off_is_an_error_that_tells_what_it_printed(world):
    @step
    async def pipeline(ws):
        await Agent("helper").chat(ws).say("exit 3")

    world.agent("helper", harness=f"{__name__}:BreaksOff")
    item = await world.run_one(pipeline)

    assert item.status == "failed"
    assert "exit code 3" in item.reason
    assert item.reason.count("0") > 900
    assert not any(KEY[-length:] in item.reason for length in range(4, len(KEY)))


async def test_a_program_that_was_killed_gets_its_turn_again(world):
    @step
    async def pipeline(ws):
        return await Agent("helper").chat(ws).say("kill -KILL $$")

    world.agent("helper", harness=f"{__name__}:BreaksOff")
    assert (await world.run_one(pipeline)).value == "Yes."


class IsKilled(Program):
    """It does what its first message says, and replies with the second one."""

    run = """
        message=$(cat)
        [[ -e ../killed ]] || { touch ../killed; eval "$message"; }
        python3 -c 'import json, sys; print(json.dumps({"kind": "reply", "text": sys.argv[1]}))' "$message"
    """


@pytest.mark.parametrize("work", ["touch page.md", "true"], ids=["with new files", "without"])
async def test_an_agent_that_killed_its_own_program_hears_that_it_was_killed(world, work):
    """`pkill node` is enough. If it heard of a service, or the same message again, it would do the same again."""

    @step
    async def pipeline(ws):
        return await Agent("helper").chat(ws).say(f"{work}; kill -KILL $$")

    world.agent("helper", harness=f"{__name__}:IsKilled")
    item = await world.run_one(pipeline)

    assert "was killed" in item.value and "service" not in item.value
