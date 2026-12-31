"""The relay through which the agents of any harness reach their model. The live tests send the real programs there."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection, HTTPException, HTTPResponse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from minicomb.engine.files.relay import Relay
from minicomb.protocols import Usage, usage_in

KEY = "sk-fake-0123456789"
MARK = "a-random-mark"
CHUNK = -1
"""That the last chunk is lost, which says that the answer is over."""
STREAM, JSON = "text/event-stream", "application/json"
GATEWAY = {"routing": {"finalProvider": "North"}, "cost": "0.5", "gatewayCost": "0.625"}


def stream(*events: dict) -> str:
    return "".join(f"event: {event.get('type')}\ndata: {json.dumps(event)}\n\n" for event in events)


@pytest.fixture
def relayed(capfd):
    """Send requests through a relay to a service that gives `answer`, and return what came back, what the service was
    asked, and the notes. With less than the usual `patience`, the service is silent on the first request until the end,
    and the programs hang up after so many seconds and ask again."""

    def relayed(
        kind: str,
        answer: str,
        *paths: str,
        status: int = 200,
        lost: int = 0,
        settings: dict | None = None,
        patience: float = 20,
        **headers: str,
    ):
        asked, over = [], threading.Event()

        class Service(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                asked.append((self.path, dict(self.headers.items()), body))
                if patience < 20 and len(asked) == 1:
                    over.wait(20)
                self.send_response(status)
                self.send_header("Content-Type", kind)
                if is_chunked := lost == CHUNK:
                    self.send_header("Transfer-Encoding", "chunked")
                else:
                    self.send_header("Content-Length", str(len(answer.encode()) + lost))
                self.end_headers()
                self.wfile.write((f"{len(answer.encode()):x}\r\n{answer}\r\n" if is_chunked else answer).encode())

            def log_message(self, *_: object) -> None:
                pass

        def ask(path: str, patience: float = patience) -> tuple[HTTPResponse, str]:
            address, _, before = relay.url.removeprefix("http://").partition("/")
            with closing(HTTPConnection(address, timeout=patience)) as connection:
                connection.request(
                    "POST", f"/{before}{path}", b'{"model": "some/model"}', {"Authorization": "Bearer none", **headers}
                )
                try:
                    response = connection.getresponse()
                    return response, response.read().decode()
                except TimeoutError:
                    connection.close()
                    return ask(path, 20)

        with ThreadingHTTPServer(("127.0.0.1", 0), Service) as service:
            service.socket.listen(1000)
            threading.Thread(target=service.serve_forever, args=(0.01,), daemon=True).start()
            url = f"http://127.0.0.1:{service.server_port}/deep/v1"
            relay = Relay("127.0.0.1", "127.0.0.1", url=url, key=KEY, session="one", mark=MARK, **settings or {})
            try:
                with ThreadPoolExecutor(len(paths)) as programs:
                    got = [*programs.map(ask, paths)]
            except HTTPException:
                got = []
            over.set()
            relay.finish()
            relay.shutdown()
            relay.server_close()
            service.shutdown()
        notes = [line.removeprefix(MARK) for line in capfd.readouterr().out.splitlines()]
        return got, asked, [usage_in(json.loads(note)) for note in notes]

    return relayed


CHAT = {"prompt_tokens": 100, "completion_tokens": 9, "prompt_tokens_details": {"cached_tokens": 80}}
BEGINS = {"input_tokens": 10, "cache_read_input_tokens": 90, "cache_creation_input_tokens": 5, "output_tokens": 1}
RESPONSE = {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 80}, "output_tokens": 9}


@pytest.mark.parametrize(
    ("path", "kind", "answer", "spent"),
    [
        (
            "/chat/completions",
            STREAM,
            stream({"choices": []}, {"choices": [], "usage": {**CHAT, "cost": 0.5}}) + "data: [DONE]\n\n",
            Usage(100, 9, 0.5, cache_read_tokens=80),
        ),
        ("/chat/completions", JSON, json.dumps({"usage": {**CHAT, "cost": 0}}, indent=2), Usage(100, 9, 0, False, 80)),
        (
            "/messages?beta=true",
            STREAM,
            stream(
                {"type": "message_start", "message": {"usage": BEGINS}},
                {"type": "message_delta", "usage": {"input_tokens": 0, "output_tokens": 50}},
                {"type": "message_delta", "provider_metadata": {"gateway": GATEWAY}},
            ),
            Usage(105, 50, 0.625, cache_read_tokens=90, cache_write_tokens=5),
        ),
        (
            "/responses",
            STREAM,
            stream(
                {"type": "response.created", "response": {"usage": None}},
                {
                    "type": "response.incomplete",
                    "response": {"usage": RESPONSE, "provider_metadata": {"gateway": GATEWAY}},
                },
            ),
            Usage(100, 9, 0.625, cache_read_tokens=80),
        ),
        (
            "/chat/completions",
            STREAM,
            stream({"choices": [{"usage": {"prompt_tokens": 100, "completion_tokens": 9, "cached_tokens": 80}}]}),
            Usage(100, 9, cache_read_tokens=80),
        ),
        (
            "/chat/completions",
            JSON,
            json.dumps({"usage": {"prompt_tokens": 100, "completion_tokens": 9, "prompt_cache_hit_tokens": 80}}),
            Usage(100, 9, cache_read_tokens=80),
        ),
        ("/chat/completions", STREAM, stream({"choices": []}), Usage()),
        ("/chat/completions", STREAM, 'data: {"usage": "none"}\n\ndata: {"usage": {"pro', Usage()),
        ("/messages/count_tokens", JSON, '{"input_tokens": 12}', None),
    ],
    ids=[
        "chat",
        "free, in many lines",
        "Messages",
        "Responses",
        "Kimi",
        "DeepSeek",
        "no word on it",
        "nonsense",
        "no answer",
    ],
)
def test_the_cost_of_each_answer_is_noted_and_the_program_gets_all_of_it(relayed, path, kind, answer, spent):
    [(response, body)], [(asked, *_)], notes = relayed(kind, answer, path)

    assert (response.status, body, asked) == (200, answer, f"/deep/v1{path}")
    assert notes == ([spent] if spent else [])


@pytest.mark.parametrize("lost", [9, CHUNK])
def test_an_answer_that_breaks_off_does_so_for_the_program_too_and_keeps_its_cost(relayed, lost):
    got, _, notes = relayed(STREAM, stream({"message": {"usage": BEGINS}}), "/messages", lost=lost)

    assert got == []
    assert notes == [Usage(105, 1, cache_read_tokens=90, cache_write_tokens=5)]


def test_the_program_never_has_the_key_and_the_service_knows_the_session(relayed):
    refusal = json.dumps({"error": f"no such key: {KEY}"})
    given = {"X-Session-Id": "two", "x-api-key": "none", "anthropic-beta": "context"}
    [(response, body)], [(_, headers, _)], notes = relayed(JSON, refusal, "/messages", status=401, **given)

    assert (response.status, body, notes) == (401, refusal.replace(KEY, "[secret]"), [])
    names = {name.lower(): value for name, value in headers.items()}
    assert (names["authorization"], names["x-session-id"]) == (f"Bearer {KEY}", "one")
    assert len(names) == len(headers) and "x-api-key" not in names and names["anthropic-beta"] == "context"


@pytest.mark.parametrize(
    ("service", "said", "rule"),
    [
        ("openrouter", {"provider": "North"}, {"provider": {"only": ["North"]}}),
        (
            "openrouter",
            {"openrouter_metadata": {"endpoints": {"available": [{"provider": "North", "selected": True}]}}},
            {"provider": {"only": ["North"]}},
        ),
        (
            "vercel",
            {"choices": [{"delta": {"provider_metadata": {"gateway": GATEWAY}}}]},
            {"providerOptions": {"gateway": {"only": ["North"]}}},
        ),
        (
            "vercel",
            {"response": {"provider_metadata": {"gateway": GATEWAY}}},
            {"providerOptions": {"gateway": {"only": ["North"]}}},
        ),
        ("", {"provider": "North"}, {}),
    ],
    ids=["OpenRouter", "OpenRouter with Responses", "Vercel", "Vercel with Responses", "a proxy"],
)
def test_all_requests_go_to_the_company_that_gave_the_first_answer(relayed, service, said, rule):
    """Many at once, as when an agent begins with subagents. A service alone takes another one now and then."""
    found = []
    settings = {"service_name": service, "on_company": lambda model, company: found.append((model, company))}
    _, asked, _ = relayed(STREAM, stream(said), *["/chat/completions"] * 9, settings=settings)

    plain = {"model": "some/model"}
    assert [body for *_, body in asked] == [plain, *[plain | rule] * 8]
    assert found == ([("some/model", "North")] if service else [])


def test_a_failure_does_not_choose_the_company_and_the_settings_do(relayed):
    first = {"service_name": "openrouter"}
    _, asked, _ = relayed(JSON, '{"provider": "North"}', *["/messages"] * 2, status=503, settings=first)
    assert [body for *_, body in asked] == [{"model": "some/model"}] * 2

    named = first | {"company": "south", "companies": {"some/model": "North"}}
    _, [(*_, body)], _ = relayed(JSON, "{}", "/messages", settings=named)
    assert body["provider"] == {"only": ["south"]}


def test_a_request_that_its_program_gave_up_holds_up_no_other(relayed):
    """The one that waits behind it is given up too, so nobody needs it at the service any more."""
    settings, found = {"service_name": "openrouter"}, []
    settings["on_company"] = lambda model, company: found.append(company)
    got, asked, _ = relayed(JSON, '{"provider": "North"}', *["/messages"] * 2, settings=settings, patience=0.5)

    assert [response.status for response, _ in got] == [200, 200]
    assert [body.get("provider") for *_, body in asked] == [None, None, {"only": ["North"]}]
    assert found == ["North"]


@pytest.mark.parametrize("told", [{"provider": KEY}, {"provider": "North", "error": {"code": 502}}])
def test_a_key_or_an_error_names_no_company(relayed, told):
    _, asked, _ = relayed(JSON, json.dumps(told), *["/messages"] * 2, settings={"service_name": "openrouter"})
    assert [body for *_, body in asked] == [{"model": "some/model"}] * 2


def test_many_requests_at_once_all_arrive(relayed):
    """Python's own server lets five wait. An agent with many subagents would lose some of its requests."""
    answer = json.dumps({"usage": {**CHAT, "cost": 0.5}})
    got, _, notes = relayed(JSON, answer, *["/chat/completions"] * 200)

    assert [body for _, body in got] == [answer] * 200
    assert notes == [Usage(100, 9, 0.5, cache_read_tokens=80)] * 200
