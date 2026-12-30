"""Settings that are fine table by table and cannot work together. Each is refused before anything starts."""

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from minicomb import Agent, SettingsError, step
from minicomb.engine.plugins import Plugins
from minicomb.engine.preflight import check_agent
from minicomb.engine.runner import check_run
from minicomb.providers import ProviderSettings
from minicomb.settings import AgentSettings, Settings, load_settings

HERE = '[provider.proxy]\nurl = "http://127.0.0.1:9/v1"\n'
PLAIN = '[provider.proxy]\nurl = "http://models.example/v1"\n'
FAR = '[provider.proxy]\nurl = "https://models.example/v1"\n'
WRITER = '[agent.writer]\nmodel = "proxy:some/model"\n'
CLOSED = "[sandbox.default]\nnetwork = false\n"


@step
async def pipeline(ws):
    """Uses nothing, so whatever is refused is refused before it."""


async def check(text: str) -> None:
    Path("minicomb.toml").write_text(text)
    await check_run(pipeline, None, load_settings(Path("minicomb.toml")))


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "sk-secret-0123456789")
    monkeypatch.setenv("PROXY_KEY", "sk-secret-0123456789")


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (HERE + WRITER, r"agent.writer: .* a sandbox, where http://127.0.0.1:9/v1 is not this machine; .* \"proxy\""),
        (HERE.replace("127.0.0.1", "localhost") + WRITER, "where http://localhost:9/v1 is not this machine"),
        (FAR + WRITER + 'options = { defaultThinkingLevl = "high" }', '"defaultThinkingLevl"; did you mean "defaultT'),
        (FAR + WRITER + 'options = { defaultThinkingLevel = "hihg" }', '"hihg"; did you mean "high"'),
        (FAR + WRITER + 'harness = "claude-code"\noptions = { defaultThinkingLevel = "high" }', "effortLevel"),
        (
            '[agent.writer]\nharness = "claude-code"\nmodel = "bedrock:openai.gpt-6"\nenv = { A = "b" }',
            "only with Claude models",
        ),
        (FAR + WRITER + "env = { A = 'b' }\n" + CLOSED, "docker cannot open a closed network for models.example"),
        (FAR + WRITER + "privileged = true", "agent.writer: `privileged` works only .* and not with `docker`"),
        (
            PLAIN + WRITER + "env = { A = 'b' }\n" + CLOSED + 'use = "sail"',
            "`network = false` in sandbox.default, it reaches its model only over HTTPS",
        ),
        (
            FAR.replace("example", "example:8443") + WRITER + "env = { A = 'b' }\n" + CLOSED + 'use = "sail"',
            "`network = false` in sandbox.default, it reaches its model only over HTTPS",
        ),
        (
            HERE + '[llm.judge]\nmodel = "proxy:some/model"',
            "provider.proxy: nothing answers at http://127.0.0.1:9/v1",
        ),
    ],
)
async def test_what_cannot_work_with_the_other_settings_is_refused(text, problem):
    with pytest.raises(SettingsError, match=problem):
        await check(text)


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (
            FAR + WRITER + 'harness = "cluade-code"',
            r'Harbor has no .* did you mean "claude-code".* if it is no solver: .*"cluade-code": no such plug-in',
        ),
        (FAR + WRITER + 'harness = "codex"\noptions = { version_ = "1" }', "Unknown option 'version_'"),
        (HERE + WRITER + 'harness = "codex"', "Harbor runs codex in a sandbox, where http://127.0.0.1:9/v1 is not"),
        (
            FAR + WRITER + 'harness = "codex"\nenv = { A = "b" }',
            "agent.writer: a solver cannot have `env`, because",
        ),
        (
            FAR + WRITER + 'harness = "codex"\nprivileged = true\n[sandbox.default]\nuse = "sail"',
            "agent.writer: a solver cannot have `privileged`, because",
        ),
        ("[trials.options]\nn_attempt = 2", "Harbor does not accept these options: n_attempt"),
    ],
)
async def test_a_solver_that_harbor_would_refuse_is_refused(text, problem):
    with pytest.raises(SettingsError, match=problem):
        await check(text)


# With `env`, it cannot be a solver, for which other rules hold.
CLAUDE = '[agent.writer]\nharness = "claude-code"\nenv = {{ A = "b" }}\nmodel = "bedrock:{}"'
OWN = '[provider.proxy]\nuse = "tests.support.fakes:FakeEndpoint"\n'
SOLVER = f'{HERE}{WRITER}harness = "codex"\n[trials.options.environment]\n'


@pytest.mark.parametrize(
    "text",
    [
        CLAUDE.format("opus"),
        CLAUDE.format("us.anthropic.claude-opus-5-6-v1:0"),
        FAR + WRITER,  # Nothing answers there, but only the agent's sandbox has to reach it.
        FAR + WRITER + 'sandbox = "big"\n[sandbox.default]\n[sandbox.big]\nmemory_mb = 8192',
        # Someone's own plug-in may give another address than the settings.
        f'{OWN}url = "http://localhost:9/v1"\n{WRITER}',
        f'{OWN}{WRITER}harness = "terminus-2"',
        f'{OWN}{WRITER}harness = "codex"',
        # Here a solver shares the network of this machine, or may do so.
        SOLVER + 'type = "singularity"',
        SOLVER + 'extra_docker_compose = ["net.yaml"]',
        SOLVER + 'import_path = "my_package:Place"',
    ],
)
async def test_what_may_work_is_not_refused(text):
    """Nobody can overrule a refusal."""
    await check(text)


async def test_an_own_harness_may_have_its_model_in_the_sandbox():
    agent = AgentSettings("writer", harness="my_package:Harness", model="some/model", provider="local")
    provider = ProviderSettings("local", use="proxy", url="http://localhost:8000/v1")
    await check_agent(agent, provider, Plugins(Settings()))
    with pytest.raises(SettingsError, match="is not this machine"):
        await check_agent(replace(agent, harness="pi"), provider, Plugins(Settings()))


def judge(url: str, model: str) -> str:
    return f'[provider.proxy]\nurl = "{url}"\nkey_env = "PROXY_KEY"\n[llm.judge]\nmodel = "proxy:{model}"\n'


async def test_a_model_or_a_key_that_the_service_refuses_is_refused(service, monkeypatch):
    await check(judge(service, "small"))
    await check(judge(service, "hidden"))
    await check(judge(service, "strict") + "options = { max_tokens = 9 }")
    with pytest.raises(SettingsError, match=r'provider.proxy: .*"smal"; did you mean "small"\?\n.* unknown model'):
        await check(judge(service, "smal"))

    monkeypatch.setenv("PROXY_KEY", "sk-limited")
    await check(judge(service, "hidden"))
    monkeypatch.setenv("PROXY_KEY", "sk-refused")
    with pytest.raises(
        SettingsError, match=r"provider.proxy: it does not show its list .*\n.* 401: wrong key"
    ) as refused:
        await check(judge(service, "small"))
    assert "sk-refused" not in str(refused.value)


async def test_a_service_that_takes_too_long_to_say_a_word_is_not_refused(service, monkeypatch):
    monkeypatch.setattr("minicomb.plugins.endpoint.CHECK_S", 0.5)
    async with asyncio.timeout(4):
        await check(judge(service, "slow"))


async def test_options_for_harbor_are_refused_when_the_agent_turns_out_to_be_no_solver(world):
    """Until `solve` gets it, an agent called `pi` can be Harbor's, whose options are other ones."""
    world.agent("writer", harness="pi", options={"reasoning_effort": "high"})

    @step
    async def write(ws):
        await Agent("writer").work(ws, "Write a poem.", until=[])

    ended = await world.run_one(write)

    assert ended.status == "failed"
    assert 'agent.writer: Pi has no setting "reasoning_effort"' in (ended.reason or "")
    assert not world.sandboxes
