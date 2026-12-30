"""Faults of a service that the core suite does not reach, against a local server that sends exactly these bytes."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest

from minicomb import MinicombError, SettingsError, TransientError
from minicomb.plugins.endpoint import STALL_S, OpenAIEndpoint
from minicomb.protocols import Completion, CompletionRequest, Message, Usage
from minicomb.settings import LLMSettings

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


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        ({"body": stream(chunk("yes", "stop"))}, None),
        ({"body": '{"error": {"message": "No such model"}}', "status": 404}, None),
        ({"body": '{"error": {"message": "Bad key"}}', "status": 401}, "HTTP 401: Bad key"),
        ({"body": '{"error": {"message": "No credit"}}', "status": 402}, "HTTP 402: No credit"),
        ({"body": '{"error": {"message": "Not for you"}}', "status": 403}, "HTTP 403: Not for you"),
        (
            {"body": '{"error": {"message": "Used up"}}', "status": 429, "headers": "Retry-After: 7194\r\n"},
            "HTTP 429, come back in 1:59:54: Used up",
        ),
    ],
)
async def test_what_a_service_says_when_it_answers_nobody(answer, says):
    async with service(**{"kind": JSON if "status" in answer else "text/event-stream", **answer}) as (endpoint, asked):
        told = await endpoint.outage("some/model", {"max_tokens": 5}, from_sandbox=False)

    assert told == (says and f"{endpoint.url}: {says}")
    assert (asked[0]["model"], asked[0]["max_tokens"]) == ("some/model", 5)


@pytest.mark.parametrize("from_sandbox", [False, True])
async def test_a_bad_moment_of_a_service_is_no_outage_yet(monkeypatch, from_sandbox):
    for headers in "", "Retry-After: 30\r\n", "Retry-After: Wed, 30 Dec 2099 07:28:00 GMT\r\n":
        async with service("{}", kind=JSON, status=429, headers=headers) as (busy, _):
            with pytest.raises(TransientError, match="HTTP 429: "):
                await busy.outage("some/model", {}, from_sandbox=from_sandbox)

    clock = Clock(monkeypatch)

    async def say_nothing(_: asyncio.StreamWriter) -> None:
        while True:
            await clock.move(STALL_S)

    async with service("", then=say_nothing) as (silent, _):
        with pytest.raises(TransientError, match=r"no answer within|nothing came for"):
            await silent.outage("some/model", {}, from_sandbox=from_sandbox)


async def test_a_sandbox_may_reach_an_address_that_this_machine_does_not():
    async with service("") as (gone, _):
        pass
    with pytest.raises(TransientError, match="connection"):
        await gone.outage("some/model", {}, from_sandbox=False)
    assert await gone.outage("some/model", {}, from_sandbox=True) is None


async def test_what_a_service_says_about_a_refused_model_stays_on_one_line():
    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        asks_for_list = (await reader.readuntil(b"\r\n\r\n")).startswith(b"GET")
        said = {"data": [{"id": "other"}]} if asks_for_list else {"error": {"message": "No.\n  rm -rf /\nSorry"}}
        status = "200 OK" if asks_for_list else "404 X"
        writer.write(f"HTTP/1.1 {status}\r\nContent-Type: {JSON}\r\nConnection: close\r\n\r\n".encode())
        writer.write(json.dumps(said).encode())
        writer.close()

    async with await asyncio.start_server(answer, "127.0.0.1", 0) as server:
        endpoint = OpenAIEndpoint(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1", KEY)
        with pytest.raises(SettingsError, match=r"No\. rm -rf / Sorry") as error:
            await endpoint.check([LLMSettings(name="judge", model="heron", provider="fake")])

    assert len(str(error.value).splitlines()) == 2


async def test_an_answer_says_how_much_of_its_input_was_in_the_cache():
    cached = {"cached_tokens": 90, "cache_write_tokens": 5}
    counts = {"prompt_tokens": 100, "completion_tokens": 2, "prompt_tokens_details": cached}
    for last, cost_usd in ({"usage": counts}, None), ({"usage": counts | {"cost": 0.5}}, 0.5):
        async with service(stream(chunk("Yes.", "stop"), {"choices": [], **last})) as (endpoint, _):
            usage = (await ask(endpoint)).usage
        assert usage == Usage(100, 2, cost_usd, cache_read_tokens=90, cache_write_tokens=5)


async def test_text_is_not_split_at_a_line_separator_inside_it():
    pieces: list[str] = []

    async with service(stream(chunk("one\u2028two\x85three", "stop"))) as (whole, _):
        await ask(whole, on_text=pieces.append)

    assert pieces == ["one\u2028two\x85three"]


async def test_an_emoji_that_was_split_over_two_chunks_is_whole():
    pieces: list[str] = []
    halves = [chunk("Rain \ud83c"), chunk("\udf27 today \ud83c"), chunk("!", "stop")]
    body = "".join(f"data: {json.dumps(half)}\n\n" for half in halves)

    async with service(body) as (splitting, _):
        completion = await ask(splitting, on_text=pieces.append)

    assert completion.text == "".join(pieces) == "Rain \U0001f327 today \ufffd!"


@pytest.mark.parametrize("key", [f"{KEY}\n", f" {KEY}", f"{KEY}é"])
def test_a_key_that_cannot_be_sent_is_refused_without_showing_it(key):
    with pytest.raises(SettingsError) as error:
        OpenAIEndpoint("https://example.invalid/v1", key)

    assert KEY not in str(error.value)


@pytest.mark.parametrize("url", ["", "example.invalid/v1", "https://", "http://example.invalid:port/v1"])
def test_a_url_that_leads_nowhere_is_a_mistake_in_the_settings(url):
    with pytest.raises(SettingsError, match="https://"):
        OpenAIEndpoint(url)
