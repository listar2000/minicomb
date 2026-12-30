"""What minicomb makes of the lines that Pi's extension prints. The live tests run Pi itself."""

import json
import os
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from minicomb.plugins.harnesses.pi import PiHarness
from minicomb.protocols import TurnEvent, Usage


def says(*content, stop="stop", spent=(0, 0, 0, 0), cost=0.0, has_price=True, may_pass=False, **error) -> str:
    names = ("input", "output", "cacheRead", "cacheWrite")
    usage = dict(zip(names, spent, strict=True)) | {"totalTokens": sum(spent), "cost": {"total": cost}}
    message = {"role": "assistant", "content": content, "usage": usage, "stopReason": stop, **error}
    return line("message_end", message=message, has_price=has_price, may_pass=may_pass)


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
    return Usage(input_tokens, output_tokens, cost_usd, from_price_list=True, **in_cache)


async def read(printed: str) -> list[TurnEvent]:
    async def lines() -> AsyncIterator[str]:
        for line in printed.splitlines():
            yield line

    return [event async for event in PiHarness().read(lines())]


async def test_a_turn_reports_text_tools_and_what_each_request_spent():
    assert await read(LOOKS + REPLIES + SETTLES) == [
        TurnEvent("usage", usage=told(1000, 100, 0.25, read=800, written=100)),
        TurnEvent("text", "Looking."),
        TurnEvent("tool", "bash: ls"),
        TurnEvent("usage", usage=told(2000, 10, 0.5)),
        TurnEvent("text", "One heron."),
        TurnEvent("reply", "One heron."),
    ]


@pytest.mark.parametrize(
    ("printed", "spent"),
    [
        (says(HERON, spent=(9, 9, 0, 0), cost=0.5, has_price=False), [told(9, 9, None)]),
        (says(HERON, spent=(9, 9, 0, 0), cost=0.0), [told(9, 9, None)]),
        (says(HERON), [told(0, 0, None)]),
        (IS_REFUSED, []),
        (says(HERON, stop="aborted", spent=(9, 1, 0, 0), cost=0.5), [told(9, 1, 0.5)]),
        (
            line(
                "session_compact",
                usage={**dict.fromkeys(("input", "output", "cacheRead", "cacheWrite"), 5)} | {"cost": {"total": 0.5}},
                has_price=True,
            ),
            [told(15, 5, 0.5, read=5, written=5)],
        ),
    ],
    ids=["the price of another model", "no price", "no word on it", "no answer", "stopped", "a summary"],
)
async def test_a_cost_is_only_told_when_pi_knows_it(printed, spent):
    assert [event.usage for event in await read(printed) if event.kind == "usage"] == spent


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


def test_on_bedrock_pi_gets_the_region_and_the_key_where_it_looks_for_them(tmp_path: Path):
    program = tmp_path / "pi"
    program.write_text("#!/bin/sh\nenv >&3\n")
    program.chmod(0o755)
    given = {"PROVIDER": "bedrock", "REGION": "eu-west-1", "KEY": "sk-fake-123", "URL": "", "OPTIONS": "{}"}
    variables = {f"MODEL_{name}": value for name, value in given.items()} | {"MODEL": "a", "MEMORY": str(tmp_path)}

    script = PiHarness.run.replace("/opt/pi/pi", str(program))
    ran = subprocess.run(["bash", "-c", script], env=os.environ | variables, input=b"", stdout=subprocess.PIPE)

    environment = dict(line.split("=", 1) for line in ran.stdout.decode().splitlines() if "=" in line)
    assert environment["MODEL_PROVIDER"] == "amazon-bedrock"
    assert (environment["AWS_BEARER_TOKEN_BEDROCK"], environment["AWS_REGION"]) == ("sk-fake-123", "eu-west-1")
