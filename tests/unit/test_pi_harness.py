"""What minicomb makes of the lines that Pi's extension prints. The live tests run Pi itself."""

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from minicomb.plugins.harnesses.pi import PiHarness
from minicomb.protocols import ReplyEvent, Usage


def says(
    *content, stop="stop", spent=(0, 0, 0, 0), cost=0.0, has_price=True, is_estimate=False, may_pass=False, **error
) -> str:
    names = ("input", "output", "cacheRead", "cacheWrite")
    usage = dict(zip(names, spent, strict=True)) | {"totalTokens": sum(spent), "cost": {"total": cost}}
    message = {"role": "assistant", "content": content, "usage": usage, "stopReason": stop, **error}
    price = {"has_price": has_price, "is_estimate": is_estimate}
    return line("message_end", message=message, may_pass=may_pass, **price)


def line(kind: str, **fields: Any) -> str:
    return json.dumps({"type": kind, **fields}) + "\n"


LOOKS = says(
    {"type": "thinking", "thinking": "Birds first."},
    {"type": "text", "text": "Looking."},
    {"type": "toolCall", "id": "1", "name": "bash", "arguments": {"command": "ls"}},
    stop="toolUse",
    spent=(100, 100, 800, 100),
    cost=0.25,
) + line("tool_execution_start", toolCallId="1", toolName="bash", args={"command": "ls"})
HERON = {"type": "text", "text": "One heron."}
REPLIES = says(HERON, spent=(2000, 10, 0, 0), cost=0.5)
IS_CUT = says(HERON, stop="length", spent=(2000, 10, 0, 0))
IS_REFUSED = says(stop="error", errorMessage="503: Overloaded", may_pass=True)
CANNOT_SUM_UP = line("session_compact_failed", errorMessage="Summarization failed: 400", may_pass=False)
SETTLES = line("agent_settled")


def told(input_tokens: int, output_tokens: int, cost_usd: float | None, read: int = 0, written: int = 0) -> Usage:
    in_cache = {"cache_read_tokens": read, "cache_write_tokens": written}
    return Usage(input_tokens, output_tokens, cost_usd, **in_cache)


async def read(printed: str) -> list[ReplyEvent]:
    async def lines() -> AsyncIterator[str]:
        for line in printed.splitlines():
            yield line

    return [event async for event in PiHarness().read(lines())]


async def test_a_reply_reports_text_tools_and_what_each_request_spent():
    assert await read(LOOKS + REPLIES + SETTLES) == [
        ReplyEvent("usage", usage=told(1000, 100, 0.25, read=800, written=100)),
        ReplyEvent("text", "Looking."),
        ReplyEvent("tool", "bash: ls"),
        ReplyEvent("usage", usage=told(2000, 10, 0.5)),
        ReplyEvent("text", "One heron."),
        ReplyEvent("done", "One heron."),
    ]


@pytest.mark.parametrize(
    ("printed", "spent"),
    [
        (says(HERON, spent=(9, 9, 0, 0), cost=0.5, has_price=False), [told(9, 9, None)]),
        (says(HERON, spent=(9, 9, 0, 0), cost=0.0), [told(9, 9, None)]),
        (says(HERON), [told(0, 0, None)]),
        (says(HERON, spent=(9, 9, 0, 0), cost=0.5, is_estimate=True), [Usage(9, 9, 0.5, is_estimate=True)]),
        (IS_REFUSED, []),
        (says(HERON, stop="aborted", spent=(9, 1, 0, 0), cost=0.5), [told(9, 1, 0.5)]),
        (
            line(
                "session_compact",
                usage={**dict.fromkeys(("input", "output", "cacheRead", "cacheWrite"), 5)} | {"cost": {"total": 0.5}},
                has_price=True,
                is_estimate=False,
            ),
            [told(15, 5, 0.5, read=5, written=5)],
        ),
    ],
    ids=[
        "the price of another model",
        "no price",
        "no word on it",
        "one of several prices",
        "no answer",
        "stopped",
        "a summary",
    ],
)
async def test_a_cost_is_only_told_when_pi_knows_it(printed, spent):
    assert [event.usage for event in await read(printed) if event.kind == "usage"] == spent


@pytest.mark.parametrize(
    ("printed", "kind", "text", "may_pass"),
    [
        (IS_REFUSED + REPLIES, "done", "One heron.", False),
        (LOOKS + IS_REFUSED, "failed", "503: Overloaded", True),
        (IS_REFUSED + CANNOT_SUM_UP, "failed", "Summarization failed: 400", False),
        (IS_CUT, "failed", "output limit", False),
    ],
    ids=["Pi tried again", "it gave up", "the session is too long", "the reply is cut off"],
)
async def test_how_a_reply_ends_depends_on_the_last_thing_that_happened(printed, kind, text, may_pass):
    end = (await read(printed + SETTLES))[-1]

    assert (end.kind, end.may_pass) == (kind, may_pass)
    assert text in end.text


async def test_a_reply_has_no_end_when_pi_was_killed_even_within_a_line():
    events = await read(LOOKS + REPLIES + SETTLES[:20])

    assert not {"done", "failed"} & {event.kind for event in events}
