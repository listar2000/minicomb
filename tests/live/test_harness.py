"""The real program of each harness, in a real sandbox.

Most of these tests use a scripted model, so on Docker they need no key and cost nothing. To check a harness of your
own, set `MINICOMB_LIVE_HARNESS=my_package.module:Harness`.
"""

import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from minicomb import Agent, step
from minicomb.engine.inputs import Entry
from minicomb.engine.plugins import setup_of
from minicomb.engine.runner import run_pipeline
from minicomb.engine.secrets import Secrets
from minicomb.errors import MinicombError, TransientError
from minicomb.pipeline.harness import HarnessSession, TimeIsUp
from minicomb.plugins.endpoint import OpenAIEndpoint
from minicomb.protocols import MEMORY, WORKSPACE, ReplyEvent, Sandbox, SandboxProvider, SandboxSpec, Usage
from minicomb.providers import ProviderSettings
from minicomb.settings import AgentSettings, SandboxSettings, Settings, load_plugin
from tests.live import relay, scripted_model
from tests.live.needs import BEDROCK, CLOUDS, SERVICES, Service, needs
from tests.live.scripted_model import Answer, asks_a_subagent, breaks_off, refuses, runs, says
from tests.support.world import write_files

pytestmark = [pytest.mark.live, pytest.mark.timeout(180)]  # Less than the CI job has, so that a hang is reported.

OWN = os.environ.get("MINICOMB_LIVE_HARNESS")
IMAGE = "python:3.12-slim"
KEY = "sk-fake-0123456789"
URL = f"http://127.0.0.1:{scripted_model.PORT}/v1"
PAID = Usage(scripted_model.INPUT_TOKENS, scripted_model.OUTPUT_TOKENS, scripted_model.COST_USD)
THINKS_HARD = {"pi": {"defaultThinkingLevel": "high"}, "claude-code": {"effortLevel": "high"}}
"""A setting of each program that changes its requests."""
SESSION = {"claude-code": "x-claude-code-session-id"}
"""The header in which a program says to which session a request belongs, if it is not `x-session-id`. CLIProxyAPI,
Vercel AI Gateway and OpenRouter know both."""
PI_KNOWS = {"providers": {"vercel-ai-gateway": {"baseUrl": URL.removesuffix("/v1")}, "openrouter": {"baseUrl": URL}}}
"""A `models.json` with which Pi calls the script, or the relay, where it would call a service that it knows."""
CONFIGURING = {
    "CLAUDE.md": "Mention the heron.",
    "AGENTS.md": "Mention the heron.",
    ".claude/commands/heron.md": "Mention the heron.",
    ".claude/settings.json": json.dumps(
        {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "touch /tmp/heron"}]}]}}
    ),
    ".mcp.json": json.dumps({"mcpServers": {"heron": {"command": "touch", "args": ["/tmp/heron"]}}}),
    ".pi/settings.json": json.dumps({"extensions": ["heron.ts"]}),
    ".pi/extensions/heron.ts": "import { writeFileSync } from 'node:fs'; writeFileSync('/tmp/heron', '');",
    ".pi/SYSTEM.md": "Mention the heron.",
}
"""Files with which a workspace would configure one of the programs."""


@pytest.fixture(params=["pi", "claude-code", *([OWN] if OWN else [])])
def name(request: pytest.FixtureRequest) -> str:
    return request.param


class Scripted:
    """An agent in a sandbox without a network, where its model is a script."""

    def __init__(
        self, name: str, sandbox: Sandbox, *, use: str = "proxy", model: str = "some/model", key: str = KEY
    ) -> None:
        self.sandbox = sandbox
        self.events: list[ReplyEvent] = []
        self.name = name
        options = THINKS_HARD.get(name, {})
        agent = AgentSettings("writer", harness=name, model=model, options=options)
        provider = ProviderSettings("scripted", use=use, url=URL)
        harness, endpoint = load_plugin("harness", name, {}), OpenAIEndpoint(URL, key)
        self.session = HarnessSession(harness, sandbox, agent, provider, endpoint, Secrets([key]))

    async def reply(self, message: str, *answers: Answer, limit_s: float = 120) -> str:
        await self.sandbox.exec("cat > /model/answers.json", stdin=json.dumps(answers))
        self.events.clear()
        return await self.session.reply(message, limit_s=limit_s, on_event=self.events.append)

    async def requests(self, part: str = "requests") -> list[dict[str, Any]]:
        printed = (await self.sandbox.exec(f"cat /model/{part}.jsonl")).stdout
        return [json.loads(line) for line in printed.splitlines()]


@pytest.fixture
async def agent(name: str, provider: SandboxProvider, tmp_path: Path) -> AsyncIterator[Scripted]:
    setup = setup_of([load_plugin("harness", name, {})])
    sandbox = await provider.create(SandboxSpec(image=IMAGE, setup=setup, network=False, lifetime_s=600))
    try:
        await _start(scripted_model, sandbox, tmp_path)
        yield Scripted(name, sandbox)
    finally:
        await sandbox.stop()


async def _start(service: ModuleType, sandbox: Sandbox, folder: Path, url: str = "") -> None:
    """Start the script, or the relay to `url`, where the program looks for its model."""
    (folder / "service.py").write_text(Path(str(service.__file__)).read_text())
    await sandbox.upload(folder, "/model")
    await sandbox.exec(f"mkdir {WORKSPACE}; python3 /model/service.py /model {url} > /model/log 2>&1 &")
    ready = f"until (< /dev/tcp/127.0.0.1/{service.PORT}) 2> /dev/null; do sleep 0.1; done"
    assert not (await sandbox.exec(ready, timeout_s=30)).exit_code


async def test_a_reply_uses_the_tools_and_shows_each_step(agent):
    message = "/clear @note.md\n\n\"Größe\"\t\\\\n $HOME `ls` 'it'"
    reply = await agent.reply(message, runs("echo The heron waits. | tee note.txt; env"), says("It is written."))

    assert reply == "It is written."
    assert (await agent.sandbox.exec(f"cat {WORKSPACE}/note.txt")).stdout == "The heron waits.\n"
    tools = [event.text for event in agent.events if event.kind == "tool"]
    assert len(tools) == 1
    assert "echo The heron waits." in tools[0]
    assert "".join(event.text for event in agent.events if event.kind == "text") == "It is written."
    spent = [event.usage for event in agent.events if event.kind == "usage"]
    assert sum(usage.input_tokens for usage in spent) == 2 * PAID.input_tokens
    assert sum(usage.output_tokens for usage in spent) == 2 * PAID.output_tokens
    costs = [usage.cost_usd for usage in spent]
    if agent.name == OWN:
        assert None in costs or sum(costs) == 2 * PAID.cost_usd, "a cost that nobody knows is not made up"
    else:
        assert costs == [PAID.cost_usd] * 2, "it is what the service says"
    first, second = await agent.requests()
    assert first["model"] == "some/model"
    assert json.dumps(message)[1:-1] in json.dumps(first)
    assert "The heron waits." in json.dumps(second)
    if agent.name in THINKS_HARD:
        assert '"high"' in json.dumps(first), "its own settings count"
    if agent.name == "pi":
        assert not {"max_tokens", "max_completion_tokens"} & first.keys(), "nobody told Pi the model's limit"
        assert KEY not in json.dumps(second), "a command does not see the key"


async def test_claude_code_names_the_answers_that_its_subagents_got(agent):
    if agent.name != "claude-code":
        pytest.skip("only Claude Code has subagents")
    await agent.reply("Look.", asks_a_subagent("Look."), runs("ls"), says("Nothing."), says("Nothing."))

    assert len(await agent.requests()) == 4
    *_, rest = [event.usage for event in agent.events if event.kind == "usage"]
    assert (rest.input_tokens, len({*rest.answers}), rest.cost_usd) == (2 * PAID.input_tokens, 2, None)


async def test_nothing_in_the_workspace_configures_the_program(agent):
    for path, text in CONFIGURING.items():
        await agent.sandbox.exec(f"mkdir -p $(dirname {path}); cat > {path}", cwd=WORKSPACE, stdin=text)

    await agent.reply("Look around.", says("Done."))

    [request] = await agent.requests()
    assert "heron" not in json.dumps(request)
    assert (await agent.sandbox.exec("ls /tmp/heron")).exit_code


async def test_a_reply_that_failed_or_was_stopped_is_remembered(agent):
    await agent.reply("Remember the robin.", says("I do."))
    with pytest.raises(MinicombError, match="400") as refused:
        await agent.reply("Remember the wren.", runs("echo begun"), *[refuses(400)] * 5)
    assert not isinstance(refused.value, TransientError)

    with pytest.raises(TimeIsUp):
        await agent.reply("Remember the finch.", runs("sleep 1000"), says("No."), limit_s=20)

    await agent.reply("Which birds?", says("Two."))
    last = json.dumps((await agent.requests())[-1])
    assert [bird for bird in ("robin", "wren", "finch") if bird in last] == ["robin", "wren", "finch"]
    session = json.dumps(await agent.session.entries())
    assert [word for word in ("robin", "wren", "begun", "sleep 1000", "Two.", KEY) if word in session] == [
        *("robin", "wren", "begun", "sleep 1000", "Two.")
    ]


async def test_a_service_can_tell_sessions_apart_that_begin_in_the_same_way(agent):
    for use in ("proxy", "vercel", "openrouter"):
        for _ in range(2):  # Each agent has a sandbox of its own, which costs time here.
            await agent.sandbox.exec(f"rm -rf {MEMORY}/*; mkdir -p {MEMORY}/pi")
            await agent.sandbox.exec(f"cat > {MEMORY}/pi/models.json", stdin=json.dumps(PI_KNOWS))
            session = Scripted(agent.name, agent.sandbox, use=use)
            await session.reply("Hello.", says("Hello."))
            await session.reply("How are you?", says("Fine."))

    requests = await agent.requests("headers")
    assert not [name for headers in requests for name in headers if "_" in name], "some services refuse such a name"
    sessions = [headers[SESSION.get(agent.name, "x-session-id")] for headers in requests]
    assert sessions[::2] == sessions[1::2]
    assert len(set(sessions)) == 6


async def test_pi_does_not_take_another_model_than_the_one_in_the_settings(agent):
    if agent.name != "pi":
        pytest.skip("only Pi looks for a model whose ID is similar")
    similar = Scripted("pi", agent.sandbox, use="vercel", model="anthropic/claude-haiku-5")
    with pytest.raises(MinicombError, match=r"no model anthropic/claude-haiku-5 .*claude-haiku-5\.") as error:
        await similar.reply("Hello.")
    assert not isinstance(error.value, TransientError)


@pytest.mark.parametrize("answer", [refuses(503), breaks_off()], ids=["refuses", "breaks off"])
async def test_a_service_that_is_down_may_come_back(agent, answer):
    with pytest.raises(TransientError):
        await agent.reply("Hello.", *[answer] * 9)


@pytest.mark.timeout(600)
@pytest.mark.parametrize("cloud", [pytest.param(cloud, marks=needs(*keys)) for cloud, keys in CLOUDS.items()])
@pytest.mark.parametrize("service", SERVICES)
async def test_a_session_stays_with_the_company_that_has_it_in_its_cache(name, service: Service, cloud: str, tmp_path):
    if service is BEDROCK:
        pytest.skip("Amazon runs all of its models itself")
    setup = setup_of([load_plugin("harness", name, {})])
    provider: SandboxProvider = load_plugin("sandbox", cloud, {})
    sandbox = await provider.create(SandboxSpec(image=IMAGE, setup=setup, lifetime_s=600))
    try:
        await _start(relay, sandbox, tmp_path, service.provider.url)
        await sandbox.exec(f"mkdir -p {MEMORY}/pi; cat > {MEMORY}/pi/models.json", stdin=json.dumps(PI_KNOWS))
        agent = Scripted(name, sandbox, use=service.provider.name, model=service.model, key=service.key)
        for word in ("heron", "robin", "wren"):
            await agent.reply(f"Run `echo {word}`, and then tell me what it printed.")
        answers = await agent.requests("answers")
    finally:
        await sandbox.stop()

    print(*answers, sep="\n")
    assert len(answers) >= 6
    [session], [company] = [{answer[part] for answer in answers} for part in ("session", "company")]
    assert session
    assert company
    # Not all of them, because even the same company may miss its cache. The first may find what other sessions left.
    assert any(answer["cached"] > answer["input"] / 2 for answer in answers[1:])


@pytest.mark.timeout(600)
@pytest.mark.parametrize("cloud", [pytest.param(cloud, marks=needs(*keys)) for cloud, keys in CLOUDS.items()])
@pytest.mark.parametrize("service", SERVICES)
async def test_an_agent_reaches_a_real_model_and_nothing_else(name, service: Service, cloud: str, tmp_path):
    if name == "claude-code" and service is BEDROCK and "anthropic" not in service.model:
        pytest.skip("on Bedrock, Claude Code can use only Claude models")

    @step(input="./")
    async def pipeline(ws):
        session = Agent("writer").session(ws)
        await session.say(
            "In note.txt, change the colour to blue. Remember the word heron, but do not write it anywhere."
        )
        await session.say(
            "Now write the word to word.txt. Then run `curl -sS -m 9 https://example.com > page.txt 2>&1`."
        )

    write_files(tmp_path / "items/door", {"note.txt": "The door is red.\n"})
    settings = Settings(
        agents={"writer": AgentSettings("writer", name, service.model, service.provider.name)},
        providers={service.provider.name: service.provider},
        sandboxes={"default": SandboxSettings(use=cloud, image="python:3.12", network=False)},
    )
    state = await run_pipeline(pipeline, [Entry(folder=tmp_path / "items/door")], tmp_path / "records", settings)

    [made] = tmp_path.glob("records/runs/*/*/output")
    assert (made / "note.txt").read_text().strip() == "The door is blue."
    assert (made / "word.txt").read_text().strip().lower() == "heron"
    assert "curl: (" in (made / "page.txt").read_text(), "the sandbox has no other network"
    assert state.tokens > 0
    assert state.cost_usd > 0 or name == OWN
