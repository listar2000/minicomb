"""How minicomb runs the program that a harness describes."""

import asyncio
import json
import os

import pytest

from minicomb import Agent, MinicombError, open_sandbox, step
from minicomb.engine.secrets import Secrets
from minicomb.errors import SandboxEnded
from minicomb.pipeline.harness import HarnessSession
from minicomb.plugins.endpoint import OpenAIEndpoint
from minicomb.protocols import ReplyEvent, SandboxSpec
from minicomb.providers import ProviderSettings
from minicomb.settings import AgentSettings, load_plugin
from tests.support.fakes import FakeSandbox
from tests.support.world import write_files


class View(FakeSandbox):
    """It stands for a view. There is no relay here, so a program gets what the settings say."""

    async def exec(self, command, *, relay=None, **options):
        self.is_relayed = relay is not None
        return await super().exec(command, **options)


class Program:
    """A harness for a small script. Each line it prints is an event."""

    install = "echo installed"
    run = ""
    session: str | None = None

    async def read(self, output):
        async for line in output:
            yield ReplyEvent(**json.loads(line))


class Repeats(Program):
    """It replies with all that it was given."""

    run = """
        given=$(python3 -c 'import json, sys; print(json.dumps(sys.argv[1:]))' \\
            "$MODEL" "$MODEL_URL" "$MODEL_KEY" "$MODEL_OPTIONS" "$(ls -A "$MEMORY")" "$(cat)" "$(pwd)" "$(env)")
        python3 -c 'import json, sys; print(json.dumps({"kind": "done", "text": sys.argv[1]}))' "$given"
    """


async def test_a_program_gets_all_it_needs_and_exports_none_of_it(world):
    @step
    async def pipeline(ws):
        return json.loads(await Agent("helper").session(ws).say("Look\naround."))

    world.agent("helper", harness=f"{__name__}:Repeats", options={"effort": "low"}, env={"BIRDS_REGION": "north"})
    item = await world.run_one(pipeline)

    *given, folder, exported = item.value
    model, url, *rest = given
    assert model == "helper/1" and url.startswith("http://10.77.") and url.endswith("/fake.invalid"), "the relay"
    assert rest == ["none", '{"effort": "low"}', "", "Look\naround."]
    assert folder.endswith("/workspace")
    assert "BIRDS_REGION=north" in exported
    assert not {"MODEL", "MEMORY"} & {line.split("=")[0].split("_")[0] for line in exported.splitlines()}


async def test_only_the_sandbox_of_an_agent_has_its_program_and_reaches_its_model(world):
    @step
    async def pipeline(ws):
        await Agent("helper").session(ws).say("Look around.")
        async with open_sandbox():
            pass

    world.agent("helper", harness=f"{__name__}:Repeats")
    await world.run_one(pipeline)

    agents, other = (sandbox.spec for sandbox in world.sandboxes)
    assert "echo installed" in agents.setup
    assert (agents.reachable, other.setup, other.reachable) == (("fake.invalid",), "", ())


AWS = ProviderSettings("aws", use="bedrock", region="eu-west-1")
AT_AWS = {"AWS_BEARER_TOKEN_BEDROCK=sk-fake-123", "AWS_REGION=eu-west-1"}


@pytest.mark.parametrize(
    ("harness", "provider", "told"),
    [
        ("pi", AWS, {"MODEL_PROVIDER=amazon-bedrock", *AT_AWS}),
        ("claude-code", AWS, {"CLAUDE_CODE_USE_BEDROCK=1", *AT_AWS}),
    ],
    ids=["pi", "claude-code"],
)
async def test_a_program_gets_the_key_of_bedrock_where_it_looks_for_it(tmp_path, harness, provider, told):
    script = '#!/bin/sh\nenv > ../environment\necho "$@" > ../arguments\nexit 3\n'
    write_files(tmp_path, dict.fromkeys(("opt/pi/pi", "bin/claude"), script))
    for program in ("opt/pi/pi", "bin/claude"):
        (tmp_path / program).chmod(0o755)
    (tmp_path / "workspace").mkdir()
    sandbox = View(SandboxSpec(env={"PATH": f"{tmp_path}/bin:{os.environ['PATH']}"}), tmp_path)
    provider = provider.completed()
    agent, endpoint = AgentSettings(harness=harness, model="a"), OpenAIEndpoint(provider.url, "sk-fake-123")
    session = HarnessSession(load_plugin("harness", harness, {}), sandbox, agent, provider, endpoint, Secrets([]))

    with pytest.raises(MinicombError, match="exit code 3"):
        await session.reply("Look.", limit_s=60, on_event=lambda event: None)

    environment = (tmp_path / "environment").read_text()
    assert told <= {*environment.splitlines()}
    assert "ANTHROPIC_AUTH_TOKEN" not in environment and not sandbox.is_relayed, "it goes there by itself"
    arguments = (tmp_path / "arguments").read_text()
    assert "--model" in arguments and "sk-fake-123" not in arguments, "anyone on the machine can list them"


class Remembers(Program):
    """It keeps the last line of each message. "break" fails the first time, and "wait" and "hang" never end."""

    run = """
        note() { echo "{\\"note\\": \\"$1\\"}" >> "$MEMORY/log-1.jsonl"; }
        message=$(tail -n 1)
        note "$message"
        case $message in
            break)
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
        echo '{"kind": "done", "text": "Yes."}'
    """
    session = "log-*.jsonl"


@pytest.mark.parametrize(("message", "noted"), [("wait", ["wait", "interrupted"]), ("hang", ["hang"])])
async def test_a_session_remembers_a_reply_that_failed_and_one_that_was_stopped(world, monkeypatch, message, noted):
    monkeypatch.setattr("minicomb.pipeline.harness.STOP_LIMIT_S", 0.5)

    @step
    async def pipeline(ws):
        session = Agent("helper").session(ws)
        await session.say("start")
        await session.say("break")
        with pytest.raises(MinicombError, match="took longer"):
            await session.say(message)
        await session.say("end")

    world.agent("helper", harness=f"{__name__}:Remembers", reply_timeout_s=2)
    await world.run_one(pipeline)

    [session] = world.out.glob("item/calls/*/sessions/*")
    notes = [json.loads(line)["note"] for line in session.read_text().splitlines()]
    assert notes == ["start", "break", "break", *noted, "end"]


class Overloaded(Program):
    """It is killed in its first reply, a service fails in the second, and it answers the third with its message."""

    run = """
        message=$(cat)
        echo >> ../replies
        case $(wc -l < ../replies) in
            1) kill -KILL $$ ;;
            2) echo '{"kind": "failed", "text": "overloaded", "may_pass": true}' ;;
            *) python3 -c 'import json, sys; print(json.dumps({"kind": "done", "text": sys.argv[1]}))' "$message" ;;
        esac
    """


async def test_an_agent_hears_that_it_was_killed_also_when_the_next_try_fails(world):
    @step
    async def pipeline(ws):
        return await Agent("helper").session(ws).say("Hello.")

    world.agent("helper", harness=f"{__name__}:Overloaded")
    item = await world.run_one(pipeline)

    assert "was killed" in item.value, item.reason


class BreaksOff(Program):
    """It does what its message says, and answers the next one with that message."""

    run = """
        message=$(cat)
        [[ -e ../broken ]] || { touch ../broken; eval "$message"; }
        python3 -c 'import json, sys; print(json.dumps({"kind": "done", "text": sys.argv[1]}))' "$message"
    """


@pytest.mark.parametrize("work", ["touch page.md", "true"], ids=["with new files", "without"])
async def test_an_agent_that_killed_its_own_program_hears_that_it_was_killed(world, work):
    """`pkill node` is enough. If it heard of a service, or the same message again, it would do the same again."""

    @step
    async def pipeline(ws):
        return await Agent("helper").session(ws).say(f"{work}; kill -KILL $$")

    world.agent("helper", harness=f"{__name__}:BreaksOff")
    item = await world.run_one(pipeline)

    assert "was killed" in item.value and "service" not in item.value


class Prints(Program):
    """It cannot read a line that was cut off."""

    run = "claude"


@pytest.mark.parametrize("harness", ["pi", "claude-code", f"{__name__}:Prints"])
async def test_a_reply_whose_sandbox_ends_fails_for_that_reason_and_not_for_the_output_that_was_cut_off(
    tmp_path, harness
):
    """Then the item starts again on a new machine. For any other reason, it would end as failed."""

    async def lost(folder):
        script = "#!/bin/sh\nprintf '{\"type\": '; touch ../begun; sleep 60\n"
        write_files(folder, dict.fromkeys(("opt/pi/pi", "bin/claude"), script))
        for program in ("opt/pi/pi", "bin/claude"):
            (folder / program).chmod(0o755)
        (folder / "workspace").mkdir()
        sandbox = View(SandboxSpec(env={"PATH": f"{folder}/bin:{os.environ['PATH']}"}), folder)
        agent, endpoint = AgentSettings(harness=harness, model="a"), OpenAIEndpoint("http://fake.invalid", None)
        provider = ProviderSettings("fake", url="http://fake.invalid").completed()
        session = HarnessSession(load_plugin("harness", harness, {}), sandbox, agent, provider, endpoint, Secrets([]))
        reply = asyncio.create_task(session.reply("Look.", limit_s=60, on_event=lambda event: None))
        while not (folder / "begun").exists():
            await asyncio.sleep(0.01)
        sandbox.lose()
        with pytest.raises(SandboxEnded):
            await reply

    # Both failures come at once, and the lost sandbox has to win, whichever is seen first. So repeat the race.
    await asyncio.gather(*(lost(tmp_path / str(number)) for number in range(12)))
