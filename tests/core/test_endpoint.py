"""The built-in endpoint, against a local service that speaks the OpenAI-compatible streaming API."""

import json
import socket
import threading
import traceback
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from minicomb import MinicombError, TransientError
from minicomb.plugins.endpoint import OpenAIEndpoint
from minicomb.protocols import Completion, CompletionRequest, Message, Usage

KEY = "sk-secret-0123456789"
DONE = "data: [DONE]"
LOST = "the connection is lost here"


@dataclass
class Answer:
    """What the service sends: the lines of a stream, or an error when `status` is not 200."""

    stream: Sequence[str | threading.Event] = ()
    """An event makes the service wait for it, and give up on the client if it never comes."""
    status: int = 200
    error: str = ""


@dataclass
class Service:
    url: str
    answers: list[Answer] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)
    """The path, headers and body of each request."""


@pytest.fixture
def service() -> Iterator[Service]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            service.requests.append({"path": self.path, "headers": self.headers, "body": body})
            answer = service.answers.pop(0)
            self.send_response(answer.status)
            if answer.status != 200:
                error = json.dumps({"error": {"code": answer.status, "message": answer.error}}).encode()
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(error)))
                self.end_headers()
                self.wfile.write(error)
                return
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            usage_wanted = (body.get("stream_options") or {}).get("include_usage")
            for line in answer.stream:
                if line == LOST or (isinstance(line, threading.Event) and not line.wait(5)):
                    self.close_connection = True
                    return
                # As OpenAI does, report the usage of a stream only to those who ask.
                if isinstance(line, str) and ('"usage"' not in line or usage_wanted):
                    # One byte at a time, because a network may split a stream anywhere.
                    for byte in f"{line}\n\n".encode():
                        self.wfile.write(b"1\r\n%c\r\n" % byte)
                    self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")

        def log_message(self, *_: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.handle_error = lambda *_: None  # A client may hang up when it has seen an error.
    service = Service(f"http://127.0.0.1:{server.server_port}/v1")
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield service
    server.shutdown()
    server.server_close()


def chunk(finish_reason: str | None = None, **delta: Any) -> str:
    choice = {"index": 0, "delta": delta, "finish_reason": finish_reason}
    return "data: " + json.dumps({"object": "chat.completion.chunk", "choices": [choice]}, ensure_ascii=False)


def usage_chunk(**usage: Any) -> str:
    return "data: " + json.dumps({"object": "chat.completion.chunk", "choices": [], "usage": usage})


REPLY = [chunk(role="assistant", content="Hi."), chunk("stop"), DONE]


async def complete(
    service: Service, answer: Answer, *, on_text: Callable[[str], None] | None = None, **request: Any
) -> Completion:
    service.answers.append(answer)
    messages = request.pop("messages", (Message("user", "Hello"),))
    endpoint = OpenAIEndpoint(url=service.url, key=KEY)
    return await endpoint.complete(CompletionRequest("some/model", messages, **request), on_text=on_text)


async def test_text_arrives_while_the_model_is_still_writing(service):
    pieces: list[str] = []
    heard = threading.Event()

    def on_text(text: str) -> None:
        pieces.append(text)
        heard.set()

    # U+2028 separates lines for Python, and not in a stream.
    stream = [": OPENROUTER PROCESSING", chunk(role="assistant", content=""), chunk(content="Größe\u2028"), heard]
    completion = await complete(service, Answer([*stream, chunk(content=" → 3"), chunk("stop"), DONE]), on_text=on_text)

    assert completion.text == "Größe\u2028 → 3"
    assert "".join(pieces) == completion.text


async def test_an_answer_that_was_cut_off_says_so_and_keeps_what_there_is(service):
    cut = await complete(service, Answer([chunk(role="assistant", content="It was"), chunk("length"), DONE]))
    whole = await complete(service, Answer(REPLY))

    assert (cut.text, cut.cut) == ("It was", True)
    assert (whole.text, whole.cut) == ("Hi.", False)


async def test_usage_is_reported_and_has_a_cost_only_when_the_service_gives_one(service):
    cached = {"cached_tokens": 90, "cache_write_tokens": 5}
    counts = {"prompt_tokens": 100, "completion_tokens": 20, "prompt_tokens_details": cached}
    priced = await complete(service, Answer([*REPLY[:2], usage_chunk(**counts, cost=0.0125), DONE]))
    at_vercel = usage_chunk(prompt_tokens=100, completion_tokens=20, cache_creation_input_tokens=5, cost=0)
    free = await complete(service, Answer([*REPLY[:2], at_vercel, DONE]))
    unpriced = await complete(service, Answer([*REPLY[:2], usage_chunk(prompt_tokens=100, completion_tokens=20), DONE]))

    assert priced.usage == Usage(100, 20, 0.0125, cache_read_tokens=90, cache_write_tokens=5)
    assert free.usage == Usage(100, 20, 0, cache_write_tokens=5)
    assert unpriced.usage == Usage(100, 20, None)


async def test_the_session_is_sent_in_the_services_format(service):
    await complete(
        service,
        Answer(REPLY),
        messages=(
            Message("system", "You edit files."),
            Message("user", "List them."),
            Message("assistant", "Which ones?"),
        ),
        session="one",
    )

    [request] = service.requests
    assert request["path"] == "/v1/chat/completions"
    assert request["headers"]["Authorization"] == f"Bearer {KEY}"
    assert request["headers"]["X-Session-Id"] == "one"
    assert request["body"]["model"] == "some/model"

    system, user, assistant = request["body"]["messages"]
    assert (system["role"], system["content"]) == ("system", "You edit files.")
    assert (user["role"], user["content"]) == ("user", "List them.")
    assert (assistant["role"], assistant["content"]) == ("assistant", "Which ones?")


async def test_a_json_schema_and_the_options_are_passed_on(service):
    schema = {"type": "object", "properties": {"verdict": {"type": "string"}}, "required": ["verdict"]}
    await complete(service, Answer(REPLY), schema=schema, options={"temperature": 0, "reasoning": {"effort": "high"}})

    [request] = service.requests
    assert request["body"]["response_format"]["type"] == "json_schema"
    assert request["body"]["response_format"]["json_schema"]["schema"] == schema
    assert request["body"]["temperature"] == 0
    assert request["body"]["reasoning"] == {"effort": "high"}


async def test_a_fault_that_may_go_away_is_transient_and_left_to_minicomb_to_retry(service):
    for status in (429, 500, 502, 503, 529):
        with pytest.raises(TransientError, match="try again soon"):
            await complete(service, Answer(status=status, error="Busy, try again soon"))
    assert len(service.requests) == 5, "an endpoint does not retry, because the display could not show it"

    with pytest.raises(TransientError):
        await complete(service, Answer([chunk(role="assistant", content="I will"), LOST]))

    failure = {"error": {"code": 502, "message": "Provider disconnected"}, "choices": [json.loads(REPLY[1][6:])]}
    with pytest.raises(TransientError, match="Provider disconnected"):
        await complete(service, Answer([chunk(role="assistant", content="I will"), f"data: {json.dumps(failure)}"]))

    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        nobody = OpenAIEndpoint(url=f"http://127.0.0.1:{unused.getsockname()[1]}/v1", key=KEY)
        with pytest.raises(TransientError):
            await nobody.complete(CompletionRequest("some/model", (Message("user", "Hello"),)))


async def test_a_refused_request_is_not_transient_and_never_shows_the_key(service):
    for status, reason in ((400, "no such model"), (401, "invalid key"), (402, "no credits left")):
        with pytest.raises(MinicombError, match=reason) as error:
            await complete(service, Answer(status=status, error=f"{reason} (key {KEY})"))
        assert not isinstance(error.value, TransientError)
        assert KEY not in "".join(traceback.format_exception(error.value))
