"""The `claude-code` harness: what it makes of Claude Code's output, and how it starts Claude Code.

The lines here have the form of Claude Code 2.1.355's, without the fields that the harness ignores.
"""

import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from minicomb import MinicombError, SettingsError
from minicomb.engine.secrets import Secrets
from minicomb.pipeline.harness import HarnessSession
from minicomb.plugins.endpoint import OpenAIEndpoint
from minicomb.plugins.harnesses.claude_code import ClaudeCodeHarness
from minicomb.protocols import ReplyEvent, SandboxSpec, Usage
from minicomb.providers import ProviderSettings
from minicomb.settings import AgentSettings
from tests.support.fakes import FakeSandbox


async def read(*messages: dict[str, Any]) -> list[ReplyEvent]:
    async def lines() -> AsyncIterator[str]:
        for message in messages:
            yield json.dumps(message)

    return [event async for event in ClaudeCodeHarness().read(lines())]


def answer(*blocks: dict[str, Any], parent: str | None = None, **fields: Any) -> dict[str, Any]:
    return {"type": "assistant", "message": {"content": blocks}, "parent_tool_use_id": parent, **fields}


def tool(name: str, **arguments: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": "toolu_1", "name": name, "input": arguments}


def spent(*tokens: int, cost: float = 0.0, basis: str = "list") -> dict[str, Any]:
    names = ("inputTokens", "cacheCreationInputTokens", "cacheReadInputTokens", "outputTokens")
    return dict(zip(names, tokens, strict=True)) | {"costUSD": cost, "costBasis": basis}


def result(text: str = "Done.", *models: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """The last line of a reply, with what each model spent in it."""
    used = {f"model-{n}": model for n, model in enumerate(models)}
    end = {"type": "result", "is_error": False, "result": text, "model_usage_since_last_result": used}
    return end | fields


def told(input_tokens: int, output_tokens: int, cost_usd: float | None, read: int = 0, written: int = 0) -> Usage:
    in_cache = {"cache_read_tokens": read, "cache_write_tokens": written}
    return Usage(input_tokens, output_tokens, cost_usd, is_estimate=True, is_sum=True, **in_cache)


async def test_a_reply_reports_texts_tools_and_what_it_spent():
    events = await read(
        answer({"type": "text", "text": "Looking at the birds."}),
        answer(tool("Bash", description="List the birds", command="ls birds")),
        answer(tool("Edit", replace_all=False, file_path="/workspace/heron.md"), parent="toolu_1"),
        answer(tool("mcp__birds__count", kinds=["heron"]), parent="toolu_1"),
        answer({"type": "text", "text": "A subagent says this."}, parent="toolu_1"),
        answer({"type": "text", "text": "Two herons."}),
        result("Two herons.", spent(155, 5, 90, 50, cost=0.5), spent(10, 0, 0, 5, cost=0.25)),
    )

    assert events == [
        ReplyEvent("text", "Looking at the birds."),
        ReplyEvent("tool", "Bash: ls birds"),
        ReplyEvent("tool", "Edit: /workspace/heron.md"),
        ReplyEvent("tool", "mcp__birds__count"),
        ReplyEvent("text", "Two herons."),
        ReplyEvent("usage", usage=told(260, 55, 0.75, read=90, written=5)),
        ReplyEvent("done", "Two herons."),
    ]


async def test_the_cost_is_unknown_when_claude_code_took_the_price_of_another_model():
    known, guessed = spent(9, 0, 0, 1, cost=0.5), spent(9, 0, 0, 1, cost=0.5, basis="unknown")

    [usage, _] = await read(result("Done.", known, guessed))

    assert usage.usage == told(18, 2, None)


@pytest.mark.parametrize(
    ("status", "error", "may_pass"),
    [
        (429, "rate_limit", True),
        (529, "server_error", True),
        (None, "server_error", True),  # a lost connection
        (401, "authentication_failed", False),
        (402, "unknown", False),
        (404, "model_not_found", False),
        (None, "invalid_request", False),  # a refusal
    ],
)
async def test_only_some_failures_may_pass(status, error, may_pass):
    message = answer({"type": "text", "text": "API Error"}, error=error)

    events = await read(message, result("API Error", spent(9, 0, 0, 1), is_error=True, api_error_status=status))

    assert events == [
        ReplyEvent("usage", usage=told(9, 1, 0.0)),
        ReplyEvent("failed", "API Error", may_pass=may_pass),
    ]


PROGRAM = """#!/bin/bash
# Notes how it was started, and prints what Claude Code would.
mkdir -p "$CLAUDE_CONFIG_DIR/projects/here"
printf '%s\n' "$@" > ../options
env > ../environment
cp "$CLAUDE_CONFIG_DIR/settings.json" ..
cat > ../message
echo 'It broke.' >&2
exit 3
"""


class Started:
    """A reply with a script that stands for Claude Code."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.sandbox = FakeSandbox(
            SandboxSpec(env={"PATH": f"{folder}/bin:{os.environ['PATH']}", "LANG": "C.UTF-8"}), folder
        )
        (folder / "bin").mkdir()
        (folder / "bin/claude").write_text(PROGRAM)
        (folder / "bin/claude").chmod(0o755)
        (folder / "workspace").mkdir()

    async def reply(
        self,
        message: str = "Look.",
        url: str = "https://birds.example/api/v1",
        provider: ProviderSettings | None = None,
    ) -> None:
        agent = AgentSettings("writer", model="some/model", options={"effortLevel": "high"})
        provider = (provider or ProviderSettings("birds", url=url)).completed()
        endpoint = OpenAIEndpoint(provider.url, "sk-fake-123")
        session = HarnessSession(ClaudeCodeHarness(), self.sandbox, agent, provider, endpoint, Secrets([]))
        with pytest.raises(MinicombError, match="exit code 3, It broke"):
            await session.reply(message, limit_s=60, on_event=lambda event: None)

    def environment(self) -> dict[str, str]:
        return dict(line.split("=", 1) for line in self.read("environment").splitlines() if "=" in line)

    def read(self, name: str) -> str:
        return (self.folder / name).read_text()


@pytest.fixture
def started(tmp_path: Path) -> Started:
    return Started(tmp_path)


@pytest.mark.timeout(10)  # Escaping the long one would take bash minutes, if it looked at each character.
@pytest.mark.parametrize(
    "message", ["/clear", "Say \"hé\"\\n\n\tto $HOME,\r\n `ls` '%s' & {}", "\n".join(['Größe: "3"'] * 10_000)]
)
async def test_a_message_reaches_the_program_as_it_is(started, message):
    await started.reply(message)

    sent = json.loads(started.read("message"))
    assert sent["message"] == {"role": "user", "content": message}
    assert sent["client_composed"] is True, "without this, Claude Code runs the command that a message starts with"


@pytest.mark.parametrize(
    "url", ["https://birds.example/api/v1", "https://birds.example/api/v1/", "https://birds.example/api"]
)
async def test_the_program_finds_the_address_and_its_settings(started, url):
    await started.reply(url=url)

    environment = started.environment()
    assert environment["ANTHROPIC_BASE_URL"] == "https://birds.example/api", "Claude Code adds /v1"
    assert environment["ANTHROPIC_AUTH_TOKEN"] == "sk-fake-123"
    assert json.loads(started.read("settings.json")) == {"effortLevel": "high"}
    assert "sk-fake-123" not in started.read("options")


async def test_on_bedrock_the_program_gets_the_region_and_the_key_and_no_address(started):
    await started.reply(provider=ProviderSettings("aws", use="bedrock", region="eu-west-1", key_env="LAB_KEY"))

    environment = started.environment()
    assert environment["CLAUDE_CODE_USE_BEDROCK"] == "1"
    assert (environment["AWS_BEARER_TOKEN_BEDROCK"], environment["AWS_REGION"]) == ("sk-fake-123", "eu-west-1")
    assert not {"ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN"} & environment.keys()


@pytest.mark.parametrize(
    "model", ["us.anthropic.claude-opus-5-6-v1:0", "claude-haiku-5-5", "opus", "arn:aws:bedrock:x"]
)
def test_on_bedrock_only_a_model_that_is_surely_of_another_company_is_refused(model):
    bedrock = ProviderSettings("bedrock", use="bedrock")
    ClaudeCodeHarness().check(AgentSettings(model=model), bedrock)
    with pytest.raises(SettingsError, match="only with Claude models"):
        ClaudeCodeHarness().check(AgentSettings(model="us.moonshotai.kimi-k3.1"), bedrock)
