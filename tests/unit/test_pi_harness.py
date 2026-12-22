"""What minicomb makes of the lines that Pi's extension prints. The live tests run Pi itself."""

from collections.abc import AsyncIterator

import pytest

from minicomb.plugins.harnesses.pi import PiHarness
from minicomb.protocols import TurnEvent, Usage

LOOKS = """\
{"type":"request","usage":{"prompt_tokens":1000,"completion_tokens":100,"cost":0.25},"may_pass":false}
{"type":"message_end","message":{"role":"assistant","content":[{"type":"thinking","thinking":"Birds first."},\
{"type":"text","text":"Looking."},{"type":"toolCall","id":"1","name":"bash","arguments":{"command":"ls"}}],\
"stopReason":"toolUse"}}
{"type":"tool_execution_start","toolCallId":"1","toolName":"bash","args":{"command":"ls"}}
"""
REPLIES = """\
{"type":"request","usage":{"prompt_tokens":2000,"completion_tokens":10},"may_pass":false}
{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"One heron."}],\
"stopReason":"stop"}}
"""
IS_CUT = REPLIES.replace('"stop"', '"length"')
IS_REFUSED = """\
{"type":"request","usage":null,"may_pass":true}
{"type":"message_end","message":{"role":"assistant","content":[],"stopReason":"error","errorMessage":"503: Overloaded"}}
"""
CANNOT_SUM_UP = """\
{"type":"request","usage":null,"may_pass":false}
{"type":"session_compact_failed","reason":"overflow","errorMessage":"Summarization failed: 400","aborted":false}
"""
SETTLES = '{"type":"agent_settled","aborted":false}\n'


async def read(printed: str) -> list[TurnEvent]:
    async def lines() -> AsyncIterator[str]:
        for line in printed.splitlines():
            yield line

    return [event async for event in PiHarness().read(lines())]


async def test_a_turn_reports_text_tools_and_what_each_request_spent():
    assert await read(LOOKS + REPLIES + SETTLES) == [
        TurnEvent("usage", usage=Usage(1000, 100, 0.25)),
        TurnEvent("text", "Looking."),
        TurnEvent("tool", "bash: ls"),
        TurnEvent("usage", usage=Usage(2000, 10, None)),
        TurnEvent("text", "One heron."),
        TurnEvent("reply", "One heron."),
    ]


@pytest.mark.parametrize(
    ("printed", "kind", "text", "may_pass"),
    [
        (IS_REFUSED + REPLIES, "reply", "One heron.", False),
        (LOOKS + IS_REFUSED, "failed", "503: Overloaded", True),
        (IS_REFUSED + CANNOT_SUM_UP, "failed", "Summarization failed: 400", False),
        (IS_CUT, "failed", "output limit", False),
    ],
    ids=["Pi tried again", "it gave up", "the chat is too long", "the reply is cut off"],
)
async def test_how_a_turn_ends_depends_on_the_last_thing_that_happened(printed, kind, text, may_pass):
    end = (await read(printed + SETTLES))[-1]

    assert (end.kind, end.may_pass) == (kind, may_pass)
    assert text in end.text


async def test_a_turn_has_no_end_when_pi_was_killed_even_within_a_line():
    events = await read(LOOKS + REPLIES + SETTLES[:20])

    assert not {"reply", "failed"} & {event.kind for event in events}
