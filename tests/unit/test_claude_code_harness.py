"""What minicomb makes of the lines that Claude Code prints. The live tests run Claude Code itself.

The lines here have the form of version 2.1.355's, without the fields that the harness ignores.
"""

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from minicomb.plugins.harnesses.claude_code import ClaudeCodeHarness
from minicomb.protocols import ReplyEvent, Usage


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
