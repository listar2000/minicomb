"""The `claude-code` harness: what it makes of Claude Code's output, and how it starts Claude Code.

The lines here have the form of Claude Code 2.1.355's, without the fields that the harness ignores.
"""

import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from minicomb import MinicombError
from minicomb.pipeline.harness import HarnessChat
from minicomb.plugins.endpoint import OpenAIEndpoint
from minicomb.plugins.harnesses.claude_code import ClaudeCodeHarness
from minicomb.protocols import ExecResult, SandboxSpec, TurnEvent, Usage
from minicomb.settings import AgentSettings
from tests.support.fakes import FakeSandbox


async def read(*messages: dict[str, Any]) -> list[TurnEvent]:
    async def lines() -> AsyncIterator[str]:
        for message in messages:
            yield json.dumps(message)

    return [event async for event in ClaudeCodeHarness().read(lines())]


def event(kind: str, **fields: Any) -> dict[str, Any]:
    return {"type": "stream_event", "event": {"type": kind, **fields}, "parent_tool_use_id": None}


def answer(id: str, *blocks: dict[str, Any], parent: str | None = None, **fields: Any) -> dict[str, Any]:
    """A complete part of an answer. It follows the pieces, if the answer came in pieces."""
    return {"type": "assistant", "message": {"id": id, "content": blocks}, "parent_tool_use_id": parent, **fields}


def tool(name: str, **arguments: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": "toolu_1", "name": name, "input": arguments}


def result(
    text: str = "Done.",
    *,
    usage: tuple[int, int, int, int] = (0, 0, 0, 0),
    in_chat: int | None = None,
    **fields: Any,
) -> dict[str, Any]:
    """The last line of a turn. `in_chat` is the output tokens of all requests since the chat began."""
    names = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
    tokens = dict(zip(names, usage, strict=True))
    models = {"some/model": {"outputTokens": usage[3] if in_chat is None else in_chat}}
    end = {"type": "result", "subtype": "success", "is_error": False, "result": text}
    return end | {"usage": tokens, "modelUsage": models} | fields


def costing(cost: float) -> dict[str, Any]:
    return event("message_delta", usage={"output_tokens": 20, "cost": cost})


def costing_on_vercel(cost: float) -> dict[str, Any]:
    return event("message_delta", usage={"output_tokens": 20}, provider_metadata={"gateway": {"cost": str(cost)}})


def request(id: str, *end: dict[str, Any]) -> list[dict[str, Any]]:
    return [event("message_start", message={"id": id}), *end]


async def test_a_turn_reports_texts_tools_and_what_it_spent():
    events = await read(
        event("message_start", message={"id": "msg_1"}),
        answer("msg_1", {"type": "text", "text": "Looking at the birds."}),
        answer("msg_1", tool("Bash", description="List the birds", command="ls birds")),
        costing(0.25),
        answer("msg_2", tool("Edit", replace_all=False, file_path="/workspace/heron.md"), parent="toolu_1"),
        answer("msg_2", tool("mcp__birds__count", kinds=["heron"]), parent="toolu_1"),
        answer("msg_3", {"type": "text", "text": "A subagent says this."}, parent="toolu_1"),
        event("message_start", message={"id": "msg_4"}),
        answer("msg_4", {"type": "text", "text": "Two herons."}),
        costing(0.5),
        result("Two herons.", usage=(155, 5, 90, 50), in_chat=80),
    )

    assert events == [
        TurnEvent("text", "Looking at the birds."),
        TurnEvent("tool", "Bash: ls birds"),
        TurnEvent("tool", "Edit: /workspace/heron.md"),
        TurnEvent("tool", "mcp__birds__count"),
        TurnEvent("text", "Two herons."),
        TurnEvent("usage", usage=Usage(250, 50, None)),  # Nothing says what the subagent's requests cost.
        TurnEvent("reply", "Two herons."),
    ]


BEFORE = {"type": "cost-state", "modelUsage": {"some/model": {"outputTokens": 40}}}


@pytest.mark.parametrize(
    ("messages", "cost"),
    [
        ([*request("msg_1", costing(0.25)), *request("msg_2", costing(0.5)), result()], 0.75),
        ([*request("msg_1", costing_on_vercel(0.25)), result()], 0.25),
        ([BEFORE, *request("msg_1", costing(0.25)), result(usage=(0, 0, 0, 20), in_chat=60)], 0.25),
        ([BEFORE, *request("msg_1", costing(0.25)), result(usage=(0, 0, 0, 20), in_chat=90)], None),
        ([*request("msg_1", costing(0.25)), *request("msg_2", event("message_delta", usage={})), result()], None),
        ([*request("msg_1", costing(0.25)), *request("msg_2"), result()], None),
        ([*request("msg_1", costing(0.25)), answer("msg_2", {"type": "text", "text": "Whole."}), result()], None),
    ],
    ids=["all", "Vercel's", "later turn", "hidden request", "no cost", "broken off", "not a stream"],
)
async def test_the_cost_is_known_when_the_endpoint_says_it_of_every_request(messages, cost):
    [usage] = [event.usage for event in await read(*messages) if event.kind == "usage"]
    assert usage.cost_usd == cost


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
    message = answer("made-up", {"type": "text", "text": "API Error"}, error=error)

    events = await read(message, result("API Error", is_error=True, api_error_status=status))

    assert events == [TurnEvent("failed", "API Error", may_pass=may_pass)]


PROGRAM = """#!/bin/bash
# Notes how it was started, and prints what Claude Code would.
mkdir -p "$CLAUDE_CONFIG_DIR/projects/here"
printf '%s\n' "$@" > ../options
env > ../environment
cat > ../message
echo '{"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"text": "Do"}}}'
echo 'It broke.' >&2
exit 3
"""


class LoudSandbox(FakeSandbox):
    printed = ""

    async def exec(self, *arguments: Any, **options: Any) -> ExecResult:
        ended = await super().exec(*arguments, **options)
        self.printed += ended.stdout
        return ended


class Started:
    """A turn with a script that stands for Claude Code."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.sandbox = LoudSandbox(
            SandboxSpec(env={"PATH": f"{folder}/bin:{os.environ['PATH']}", "LANG": "C.UTF-8"}), folder
        )
        (folder / "bin").mkdir()
        (folder / "bin/claude").write_text(PROGRAM)
        (folder / "bin/claude").chmod(0o755)
        (folder / "workspace").mkdir()

    async def turn(self, message: str = "Look.", url: str = "https://birds.example/api/v1") -> None:
        agent = AgentSettings("writer", model="some/model", options={"temperature": 0})
        chat = HarnessChat(ClaudeCodeHarness(), self.sandbox, agent, OpenAIEndpoint(url, "sk-fake-123"))
        with pytest.raises(MinicombError, match="exit code 3, It broke"):
            await chat.turn(message, on_event=lambda event: None)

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
    await started.turn(message)

    sent = json.loads(started.read("message"))
    assert sent["message"] == {"role": "user", "content": message}
    assert sent["client_composed"] is True, "without this, Claude Code runs the command that a message starts with"


@pytest.mark.parametrize(
    "url", ["https://birds.example/api/v1", "https://birds.example/api/v1/", "https://birds.example/api"]
)
async def test_the_program_finds_the_endpoint_and_the_options_in_its_environment(started, url):
    await started.turn(url=url)

    environment = dict(line.split("=", 1) for line in started.read("environment").splitlines() if "=" in line)
    assert environment["ANTHROPIC_BASE_URL"] == "https://birds.example/api", "Claude Code adds /v1"
    assert environment["ANTHROPIC_AUTH_TOKEN"] == "sk-fake-123"
    assert json.loads(environment["CLAUDE_CODE_EXTRA_BODY"]) == {"temperature": 0}
    assert "sk-fake-123" not in started.read("options")


async def test_the_text_does_not_leave_the_sandbox_word_by_word(started):
    await started.turn()

    assert "content_block_delta" not in started.sandbox.printed, "that keeps a processor busy with a few hundred agents"
