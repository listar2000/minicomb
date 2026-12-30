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
    ],
)
async def test_an_agent_that_cannot_work_with_its_other_settings_is_refused(text, problem):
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
    pytest.importorskip("harbor")
    with pytest.raises(SettingsError, match=problem):
        await check(text)


async def test_a_solver_may_have_a_sandbox_that_it_does_not_use(service):
    """As a copy of `agent.default` can."""
    pytest.importorskip("harbor")
    solver = '[agent.solver]\nharness = "terminus-2"\nmodel = "proxy:small"\nsandbox = "big"\n'
    await check(f'[provider.proxy]\nurl = "{service}"\n{solver}[sandbox.default]\n[sandbox.big]\nmemory_mb = 8192')


async def test_the_address_of_an_own_provider_is_not_judged_before_its_plug_in_gives_it():
    own = '[provider.proxy]\nuse = "tests.support.fakes:FakeEndpoint"\n'
    await check(f'{own}url = "http://localhost:9/v1"\n{WRITER}')
    pytest.importorskip("harbor")
    for harness in "terminus-2", "codex":
        await check(f'{own}{WRITER}harness = "{harness}"')


async def test_a_solver_may_reach_this_machine_where_harbor_shares_its_network():
    pytest.importorskip("harbor")
    solver = f'{HERE}{WRITER}harness = "codex"\n[trials.options.environment]\n'
    for free in 'type = "singularity"', 'extra_docker_compose = ["net.yaml"]', 'import_path = "my_package:Place"':
        await check(solver + free)
    with pytest.raises(SettingsError, match="is not this machine"):
        await check(solver + 'type = "modal"')


async def test_a_provider_that_only_an_agent_uses_does_not_have_to_answer_this_machine():
    """Its sandbox may reach more, such as `host.docker.internal` in Docker Desktop."""
    await check(FAR + WRITER)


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


async def test_a_provider_where_nothing_answers_is_refused_at_once():
    with pytest.raises(SettingsError, match=r"provider.proxy: nothing answers at http://127.0.0.1:9/v1"):
        await check(HERE + '[llm.judge]\nmodel = "proxy:some/model"')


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
