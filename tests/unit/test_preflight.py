"""Settings that are fine table by table and cannot work together. Each is refused before anything starts."""

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

import minicomb.harbor  # noqa: F401
from minicomb import SettingsError, TransientError, step
from minicomb.engine.record.inputs import Entry
from minicomb.engine.record.names import find
from minicomb.engine.run.plugins import Plugins
from minicomb.engine.run.preflight import check_agent
from minicomb.engine.run.runner import How, check_run, resume, run_pipeline
from minicomb.plugins.endpoint import OpenAIEndpoint
from minicomb.plugins.sandboxes.docker import DockerProvider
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
    await check_run(pipeline, [Entry()], Path("records"), load_settings(Path("minicomb.toml")))


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "sk-secret-0123456789")
    monkeypatch.setenv("PROXY_KEY", "sk-secret-0123456789")
    monkeypatch.setenv("TYPESAFE_API_KEY", "sk-secret-0123456789")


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
        (FAR + WRITER + "privileged = true", "agent.writer: docker cannot give an agent .* `privileged`"),
        (FAR + WRITER + "privileged = true\nharness = 'mine:Own'", "agent.writer: docker cannot give an agent"),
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
        (HERE + '[decider.triage]\nmodel = "proxy:some/model"', "provider.proxy: the connection to .*:9/v1 failed"),
        ('[decider.triage]\nmodel = "bedrock:some/model"', "decider.triage: bedrock has no decision models"),
        ('[llm.judge]\nmodel = "typesafe:jev-latest"', "llm.judge: typesafe has only decision models"),
        (FAR + WRITER + 'company = "north"', "agent.writer.company: proxy has no choice of companies"),
    ],
)
async def test_what_cannot_work_with_the_other_settings_is_refused(text, problem):
    with pytest.raises(SettingsError, match=problem):
        await check(text)


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (
            FAR + WRITER + 'service = "harbor"\nharness = "cluade-code"',
            r'Harbor has no agent "cluade-code".* did you mean "claude-code"',
        ),
        (
            FAR + WRITER + 'service = "harbor"\nharness = "codex"\noptions = { version_ = "1" }',
            "Unknown option 'version_'",
        ),
        (
            HERE + WRITER + 'service = "harbor"\nharness = "codex"',
            "Harbor runs codex in a sandbox, where http://127.0.0.1:9/v1 is not",
        ),
        (
            FAR + WRITER + 'service = "harbor"\nharness = "codex"\nenv = { A = "b" }',
            "it cannot have `env`, `pass_env`, `privileged` or `company`",
        ),
        ("[service.harbor.options]\nn_attempt = 2", "Harbor does not accept these options: n_attempt"),
    ],
)
async def test_a_solver_that_harbor_would_refuse_is_refused(text, problem):
    with pytest.raises(SettingsError, match=problem):
        await check(text)


CLAUDE = '[agent.writer]\nharness = "claude-code"\nmodel = "bedrock:{}"'
OWN = '[provider.proxy]\nuse = "tests.support.fakes:FakeEndpoint"\n'
SOLVER = f'{HERE}{WRITER}service = "harbor"\nharness = "codex"\n[service.harbor.options.environment]\n'


@pytest.mark.parametrize(
    "text",
    [
        CLAUDE.format("opus"),
        CLAUDE.format("us.anthropic.claude-opus-5-6-v1:0"),
        FAR + WRITER,  # Nothing answers there, but only the agent's sandbox has to reach it.
        # Someone's own plug-in may give another address than the settings.
        f'{OWN}url = "http://localhost:9/v1"\n{WRITER}',
        f'{OWN}{WRITER}service = "harbor"\nharness = "terminus-2"',
        f'{OWN}{WRITER}service = "harbor"\nharness = "harbor.agents.installed.pi:Pi"',
        # Here a solver shares the network of this machine, or may do so.
        SOLVER + 'type = "singularity"',
        SOLVER + 'extra_docker_compose = ["net.yaml"]',
        SOLVER + 'import_path = "harbor.environments.singularity:SingularityEnvironment"',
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


@pytest.mark.parametrize("error", [SettingsError, TransientError])
async def test_a_computer_that_cannot_hold_an_item_is_noticed_before_anything_is_paid(
    service, monkeypatch, tmp_path, error
):
    """`--dry` starts nothing, and a pipeline without agents may not need Docker at all."""
    happened = []

    async def answers(*_) -> None:
        """Docker does, and has enough CPUs."""

    async def refuses(*_) -> None:
        happened.append("tried")
        raise error("no rights")

    async def pay(*_) -> None:
        happened.append("paid")

    monkeypatch.setattr(DockerProvider, "check", answers)
    monkeypatch.setattr(DockerProvider, "create", refuses)
    monkeypatch.setattr(OpenAIEndpoint, "check", pay)
    await check(judge(service, "small") + '[agent.writer]\nmodel = "far:some/model"\n' + FAR.replace("proxy", "far"))
    assert happened == ["paid"]
    refused = load_settings(Path("minicomb.toml"))
    with pytest.raises(error, match="no rights"):
        await run_pipeline(pipeline, [Entry()], tmp_path / "june", refused)
    assert happened == ["paid", "tried"]
    await check(judge(service, "small"))
    fine = load_settings(Path("minicomb.toml"))
    state = await run_pipeline(pipeline, [Entry()] * 2, tmp_path / "july", fine)
    assert happened == ["paid", "tried", "paid", "paid"]

    hows = dict(zip(state.items, [How(pipeline, fine), How(pipeline, refused)], strict=True))
    with pytest.raises(error, match="no rights"):
        await resume(find(tmp_path / "july")[0], hows, redo=["pipeline"])
    assert happened == ["paid", "tried", "paid", "paid", "tried"]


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
