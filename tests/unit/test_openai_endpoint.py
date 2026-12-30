"""Faults of a service that the core suite does not reach, against a local server that sends exactly these bytes."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest

from minicomb import MinicombError, TransientError
from minicomb.plugins.endpoint import OpenAIEndpoint
from minicomb.protocols import Completion, CompletionRequest, Message

JSON = "application/json"


@asynccontextmanager
async def service(
    body: str,
    *,
    status: int = 200,
    kind: str = "text/event-stream",
    headers: str = "",
    then: Callable[[asyncio.StreamWriter], Awaitable[None]] | None = None,
) -> AsyncIterator[OpenAIEndpoint]:
    """An endpoint whose service answers with `body`. With `then`, it does that before it closes the connection."""

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode().lower()
        length = int(head.split("content-length: ")[1].split("\r\n")[0])
        await reader.readexactly(length)
        writer.write(f"HTTP/1.1 {status} X\r\nContent-Type: {kind}\r\n{headers}Connection: close\r\n\r\n".encode())
        writer.write(body.encode())
        if then:
            await then(writer)
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    try:
        yield OpenAIEndpoint(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1", "sk-fake")
    finally:
        server.close()


async def ask(endpoint: OpenAIEndpoint, on_text: Callable[[str], None] | None = None) -> Completion:
    return await endpoint.complete(CompletionRequest("some/model", (Message("user", "Hi"),)), on_text=on_text)


def stream(*chunks: dict[str, Any], done: bool = True) -> str:
    lines = [f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n" for chunk in chunks]
    return "".join(lines) + ("data: [DONE]\n\n" if done else "")


def chunk(content: str | None = None, finish: str | None = None) -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": {"content": content}, "finish_reason": finish}]}


async def test_an_answer_that_stalls_on_an_open_connection_is_given_up(monkeypatch):
    monkeypatch.setattr("minicomb.plugins.endpoint.STALL_S", 0.1)

    async with service(stream(chunk("I will"), done=False), then=lambda _: asyncio.sleep(10)) as stalled:
        with pytest.raises(TransientError, match="stalled"):
            await ask(stalled)


async def test_signs_of_life_do_not_keep_an_answer_waiting_forever(monkeypatch):
    monkeypatch.setattr("minicomb.plugins.endpoint.ANSWER_S", 0.1)

    async def show_signs_of_life(writer: asyncio.StreamWriter) -> None:
        while not writer.is_closing():
            writer.write(b": PROCESSING\n\n")
            await asyncio.sleep(0.01)

    async with service("", then=show_signs_of_life) as thinking:
        with pytest.raises(TransientError, match="not finished"):
            await ask(thinking)


@pytest.mark.parametrize(
    ("answer", "transient", "reason"),
    [
        ({"body": stream(chunk("Half"), done=False)}, True, "before it was complete"),
        ({"body": stream(chunk("Half", "error"))}, True, "before it was complete"),
        ({"body": "data: <html>Bad gateway</html>\n\n"}, True, "Bad gateway"),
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
        ({"body": "{}", "kind": JSON, "status": 429, "headers": "Retry-After: 7194\r\n"}, False, "back in 1:59:54"),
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
    async with service(**answer) as faulty:
        with pytest.raises(MinicombError, match=reason) as error:
            await ask(faulty)

    assert isinstance(error.value, TransientError) == transient


async def test_an_emoji_that_was_split_over_two_chunks_is_whole():
    pieces: list[str] = []
    halves = [chunk("Rain \ud83c"), chunk("\udf27 today \ud83c"), chunk("!", "stop")]
    body = "".join(f"data: {json.dumps(half)}\n\n" for half in halves)

    async with service(body) as splitting:
        completion = await ask(splitting, pieces.append)

    assert completion.text == "".join(pieces) == "Rain \U0001f327 today \ufffd!"
