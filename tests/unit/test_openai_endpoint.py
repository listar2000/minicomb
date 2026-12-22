"""Faults of a service that the core suite does not reach, against a local server that sends exactly these bytes."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest

from minicomb import MinicombError, SettingsError, TransientError
from minicomb.plugins.endpoint import STALL_S, OpenAIEndpoint
from minicomb.protocols import Completion, CompletionRequest, Message, ToolCall

KEY = "sk-secret-0123456789"
JSON = "application/json"


class Clock:
    """The event loop's time, which stands still until a test moves it. So no test depends on the machine's speed."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        loop = asyncio.get_running_loop()
        self._now = loop.time()
        self._waiting = asyncio.Event()
        call_at = loop.call_at

        def noted_call_at(*args: Any, **kwargs: Any) -> asyncio.TimerHandle:
            self._waiting.set()
            return call_at(*args, **kwargs)

        monkeypatch.setattr(loop, "time", lambda: self._now)
        monkeypatch.setattr(loop, "call_at", noted_call_at)

    async def move(self, seconds: float) -> None:
        """Let time pass, but only once something has begun to wait with a limit, as the endpoint does for each read."""
        self._waiting.clear()
        await self._waiting.wait()
        self._now += seconds
        await asyncio.sleep(0)  # so that a limit that has now passed ends the wait before anything else happens


@asynccontextmanager
async def service(
    body: str,
    *,
    status: int = 200,
    kind: str = "text/event-stream",
    headers: str = "",
    then: Callable[[asyncio.StreamWriter], Awaitable[None]] | None = None,
) -> AsyncIterator[tuple[OpenAIEndpoint, list[dict[str, Any]]]]:
    """An endpoint whose service answers with `body`, and the requests it got.

    With `then`, the service does that before it closes the connection.
    """
    requests: list[dict[str, Any]] = []

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode().lower()
        length = int(head.split("content-length: ")[1].split("\r\n")[0])
        requests.append(json.loads(await reader.readexactly(length)))
        writer.write(f"HTTP/1.1 {status} X\r\nContent-Type: {kind}\r\n{headers}Connection: close\r\n\r\n".encode())
        writer.write(body.encode())
        if then:
            await then(writer)
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    try:
        yield OpenAIEndpoint(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1", KEY), requests
    finally:
        server.close()


async def ask(endpoint: OpenAIEndpoint, *messages: Message, on_text: Callable[[str], None] | None = None) -> Completion:
    return await endpoint.complete(
        CompletionRequest("some/model", messages or (Message("user", "Hi"),)), on_text=on_text
    )


def stream(*chunks: dict[str, Any], done: bool = True) -> str:
    lines = [f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n" for chunk in chunks]
    return "".join(lines) + ("data: [DONE]\n\n" if done else "")


def chunk(content: str | None = None, finish: str | None = None) -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": {"content": content}, "finish_reason": finish}]}


def call_chunk(arguments: str, name: str | None = None, **mark: Any) -> dict[str, Any]:
    piece = {**mark, "function": {"name": name, "arguments": arguments}}
    return {"choices": [{"index": 0, "delta": {"tool_calls": [piece]}, "finish_reason": None}]}


async def test_an_answer_that_stalls_on_an_open_connection_is_given_up(monkeypatch):
    clock = Clock(monkeypatch)

    async def say_nothing(_: asyncio.StreamWriter) -> None:
        while True:
            await clock.move(STALL_S)

    async with service(stream(chunk("I will"), done=False), then=say_nothing) as (stalled, _):
        with pytest.raises(TransientError, match="stalled"):
            await ask(stalled)


async def test_signs_of_life_give_a_model_time_to_think_but_not_forever(monkeypatch):
    clock = Clock(monkeypatch)

    async def show_signs_of_life(writer: asyncio.StreamWriter) -> None:
        while True:
            writer.write(b": PROCESSING\n\n")
            await clock.move(STALL_S / 2)

    async with service("", then=show_signs_of_life) as (thinking, _):
        with pytest.raises(TransientError, match="not finished"):
            await ask(thinking)


@pytest.mark.parametrize(
    ("answer", "transient", "reason"),
    [
        ({"body": stream(chunk("Half"), done=False)}, True, "before it was complete"),
        ({"body": stream(chunk("Half"))}, True, "before it was complete"),
        ({"body": stream(chunk("Half", "error"))}, True, "before it was complete"),
        ({"body": "data: <html>Bad gateway</html>\n\n"}, True, "Bad gateway"),
        ({"body": "data: null\n\n"}, True, "null"),
        ({"body": stream({"error": {"code": "x", "message": "Lost it", "type": "server_error"}})}, True, "Lost it"),
        ({"body": stream({"error": {"code": 400, "message": "Too long"}, "choices": []})}, False, "Too long"),
        ({"body": stream({"error": {"code": "x", "message": "No", "type": "invalid_request_error"}})}, False, "No"),
        ({"body": stream(chunk("Half", "content_filter"))}, False, "content filter"),
        ({"body": '{"error": {"code": 429, "message": "Slow down"}}', "kind": JSON}, True, "Slow down"),
        ({"body": '{"error": {"code": 403, "message": "Flagged"}}', "kind": JSON}, False, "Flagged"),
        ({"body": "<html>Welcome</html>", "kind": "text/html"}, False, "is the url right"),
        ({"body": "<html>Time-out</html>", "kind": "text/html", "status": 524}, True, "Time-out"),
        ({"body": '{"error": {"message": "Busy", "metadata": "eu"}}', "kind": JSON, "status": 429}, True, "Busy"),
        ({"body": "{}", "kind": JSON, "status": 408}, True, "408"),
        ({"body": "{}", "kind": JSON, "status": 409}, True, "409"),
        ({"body": "{}", "kind": JSON, "status": 402}, False, "402"),
        ({"body": "{}", "kind": JSON, "status": 402, "headers": "Retry-After: 5\r\n"}, True, "402"),
        (
            {
                "body": '{"error": {"message": "Provider returned error", "metadata": {"raw": "no such tool"}}}',
                "kind": JSON,
                "status": 400,
            },
            False,
            "no such tool",
        ),
    ],
)
async def test_only_a_fault_that_may_go_away_is_transient(answer, transient, reason):
    async with service(**answer) as (faulty, _):
        with pytest.raises(MinicombError, match=reason) as error:
            await ask(faulty)

    assert isinstance(error.value, TransientError) == transient


async def test_text_is_not_split_at_a_line_separator_inside_it():
    pieces: list[str] = []

    async with service(stream(chunk("one\u2028two\x85three", "stop"))) as (whole, _):
        await ask(whole, on_text=pieces.append)

    assert pieces == ["one\u2028two\x85three"]


async def test_an_emoji_that_was_split_over_two_chunks_is_whole():
    pieces: list[str] = []
    call = [call_chunk('{"text": "\ud83c', "say", index=0, id="a"), call_chunk('\udf27"}', index=0)]
    halves = [chunk("Rain \ud83c"), chunk("\udf27 today \ud83c"), *call, chunk("!", "stop")]
    body = "".join(f"data: {json.dumps(half)}\n\n" for half in halves)

    async with service(body) as (splitting, _):
        completion = await ask(splitting, on_text=pieces.append)

    assert completion.text == "".join(pieces) == "Rain \U0001f327 today \ufffd!"
    assert completion.tool_calls == (ToolCall("a", "say", {"text": "\U0001f327"}),)


@pytest.mark.parametrize(
    "marks",
    [
        [dict(index=0, id="a", name="read"), dict(index=0, id="a", name="read"), dict(index=1, id="b", name="read")],
        [dict(index=0, id="a", name="read"), dict(index=0), dict(index=0, id="b", name="read")],
        [dict(id="a", name="read"), dict(), dict(id="b", name="read")],
        [dict(index=0, id="a", name="read"), dict(index=0, id="x"), dict(index=1, id="b", name="read")],
        [dict(index=0, name="read"), dict(index=0, id="a"), dict(index=1, id="b", name="read")],
    ],
    ids=["all repeated", "the same index for each call", "no index", "a new ID in every piece", "the ID later"],
)
async def test_tool_calls_are_told_apart_when_a_service_marks_them_loosely(marks):
    written = ['{"lines":', " 3}", ""]
    chunks = [call_chunk(text, **mark) for text, mark in zip(written, marks, strict=True)]

    async with service(stream(*chunks, chunk(None, "tool_calls"))) as (loose, _):
        completion = await ask(loose)

    assert completion.tool_calls == (ToolCall("a", "read", {"lines": 3}), ToolCall("b", "read", {}))


@pytest.mark.parametrize(
    ("deltas", "back"),
    [
        ([{"reasoning_content": "Up \ud83d"}, {"reasoning_content": "\ude80"}], {"reasoning_content": "Up \U0001f680"}),
        ([{"reasoning": "Two "}, {"reasoning": "steps.", "reasoning_details": []}], {"reasoning": "Two steps."}),
        (
            [
                {"reasoning": "Two ", "reasoning_details": [{"type": "reasoning.text", "text": "Two ", "index": 0}]},
                {
                    "reasoning": "steps.",
                    "reasoning_details": [{"type": "reasoning.text", "text": "steps.", "index": 0}],
                },
                {"reasoning_details": [{"type": "reasoning.text", "text": "", "signature": "abc", "index": 0}]},
                {"reasoning_details": [{"type": "reasoning.text", "text": "Three.", "index": 0}]},
                {"reasoning_details": [{"type": "reasoning.encrypted", "data": "uvw"}]},
                {"reasoning_details": [{"type": "reasoning.encrypted", "data": "xyz"}]},
            ],
            {
                "reasoning_details": [
                    {"type": "reasoning.text", "text": "Two steps.", "index": 0, "signature": "abc"},
                    {"type": "reasoning.text", "text": "Three.", "index": 0},
                    {"type": "reasoning.encrypted", "data": "uvw"},
                    {"type": "reasoning.encrypted", "data": "xyz"},
                ]
            },
        ),
        ([{"reasoning": None, "reasoning_details": []}], {"reasoning_details": []}),
        ([{"reasoning": None}], {}),
    ],
    ids=["content", "text", "parts", "empty", "none"],
)
async def test_what_a_model_thought_goes_back_in_the_form_it_came(deltas, back):
    chunks = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]} for delta in deltas]
    escaped = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)  # Only so can it hold half an emoji.
    async with service(escaped + stream(chunk("Hi.", "stop"))) as (endpoint, requests):
        first = await ask(endpoint)
        await ask(endpoint, Message("assistant", first.text, reasoning=first.reasoning))

    assert first.text == "Hi."
    assert requests[1]["messages"] == [{"role": "assistant", "content": "Hi.", **back}]


async def test_a_broken_tool_call_is_sent_back_as_an_object_that_shows_what_the_model_wrote():
    broken = Message("assistant", "\n", (ToolCall("call_0", "bash", '{"command": "ec'),))
    answered = Message("tool", "That was not JSON.", tool_call_id="call_0")

    async with service(stream(chunk("Sorry.", "stop"))) as (strict, requests):
        await ask(strict, Message("user", "Go."), broken, answered)

    sent = requests[0]["messages"][1]
    assert '{"command": "ec' in json.loads(sent["tool_calls"][0]["function"]["arguments"]).values()
    assert sent["content"] is None, "some services refuse a blank text"


@pytest.mark.parametrize("key", [f"{KEY}\n", f" {KEY}", f"{KEY}é"])
def test_a_key_that_cannot_be_sent_is_refused_without_showing_it(key):
    with pytest.raises(SettingsError) as error:
        OpenAIEndpoint("https://example.invalid/v1", key)

    assert KEY not in str(error.value)


@pytest.mark.parametrize("url", ["", "example.invalid/v1", "https://", "http://example.invalid:port/v1"])
def test_a_url_that_leads_nowhere_is_a_mistake_in_the_settings(url):
    with pytest.raises(SettingsError, match="https://"):
        OpenAIEndpoint(url)
