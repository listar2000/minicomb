"""Settings that are fine table by table and cannot work together. Each is refused before anything starts."""

from pathlib import Path

import pytest

from minicomb import Agent, SettingsError, step
from minicomb.engine.runner import check_run
from minicomb.settings import load_settings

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
        (FAR + WRITER + 'options = { defaultThinkingLevl = "high" }', '"defaultThinkingLevl"; did you mean "defaultT'),
        (FAR + WRITER + 'options = { defaultThinkingLevel = "hihg" }', '"hihg"; did you mean "high"'),
        (FAR + WRITER + 'harness = "claude-code"\noptions = { defaultThinkingLevel = "high" }', "effortLevel"),
        (
            '[agent.writer]\nharness = "claude-code"\nmodel = "bedrock:openai.gpt-6"\nenv = { A = "b" }',
            "only with Claude models",
        ),
        (FAR + WRITER + 'sandbox = "big"\n[sandbox.small]', r"agent.writer: .* no \[sandbox.big\]"),
        (FAR + WRITER + "env = { A = 'b' }\n" + CLOSED, "docker cannot open a closed network for models.example"),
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
            r'"cluade-code": no such plug-in.* For a solver: Harbor has no .* did you mean "claude-code"',
        ),
        (FAR + WRITER + 'harness = "codex"\noptions = { version_ = "1" }', "Unknown option 'version_'"),
        (HERE + WRITER + 'harness = "codex"', "Harbor runs codex in a sandbox, where http://127.0.0.1:9/v1 is not"),
        ("[trials.options]\nn_attempt = 2", "Harbor does not accept these options: n_attempt"),
    ],
)
async def test_a_solver_that_harbor_would_refuse_is_refused(text, problem):
    pytest.importorskip("harbor")
    with pytest.raises(SettingsError, match=problem):
        await check(text)


def judge(url: str, model: str) -> str:
    return f'[provider.proxy]\nurl = "{url}"\nkey_env = "PROXY_KEY"\n[llm.judge]\nmodel = "proxy:{model}"\n'


async def test_a_model_or_a_key_that_the_service_refuses_is_refused(service, monkeypatch):
    await check(judge(service, "small"))
    await check(judge(service, "hidden"))
    with pytest.raises(SettingsError, match=r'provider.proxy: .*"smal"; did you mean "small"\? .* unknown model'):
        await check(judge(service, "smal"))

    monkeypatch.setenv("PROXY_KEY", "sk-limited")
    await check(judge(service, "hidden"))
    monkeypatch.setenv("PROXY_KEY", "sk-refused")
    with pytest.raises(SettingsError, match=r"provider.proxy: it refuses the key.* 401: wrong key") as refused:
        await check(judge(service, "small"))
    assert "sk-refused" not in str(refused.value)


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
