"""Deciders in a run, against a local service that speaks TypeSafe's format."""

import asyncio
import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from minicomb import Choice, Decider, MinicombError, Score, YesNo, step
from minicomb.engine.parts import Parts, spent_by_agent
from minicomb.engine.record import Record
from tests.support.world import KEY

QUESTIONS = {
    "scriptable": YesNo("Can a script solve it?", yes="a script alone is enough"),
    "topic": Choice("What is it about?", {"disk": "storage", "other": ""}),
    "clarity": Score("How clear is it?", ["vague", "usable", "precise"]),
}


@dataclass
class Service:
    url: str = ""
    answers: dict[str, Any] = field(default_factory=dict)
    """What it answers to questions of these names."""
    requests: list[dict[str, Any]] = field(default_factory=list)


@pytest.fixture
def service() -> Iterator[Service]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            service.requests.append({"path": self.path, **body})
            answers = {"yes": {"type": "noul", "noul": 1}} | service.answers
            usage = {"input_tokens": 200, "output_tokens": 0, "cost": 0.000004}
            told = json.dumps({"answers": {k: v for k, v in answers.items() if k in body["questions"]}, "usage": usage})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(told.encode())

        def log_message(self, *_: Any) -> None:
            pass

    class Server(ThreadingHTTPServer):
        request_queue_size = 500  # The usual 5 would refuse some of many requests at once.

    server = Server(("127.0.0.1", 0), Handler)
    service = Service(f"http://127.0.0.1:{server.server_port}/v1")
    service.answers = {
        "scriptable": {"type": "noul", "noul": 0.93},
        "topic": {"type": "choice", "choice": "disk", "probabilities": {"disk": 0.8, "other": 0.2}},
        "clarity": {"type": "score", "score": 1.7, "probabilities": {"0": 0, "1": 0.3, "2": 0.7}},
    }
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield service
    server.shutdown()
    server.server_close()


async def test_a_decider_answers_the_three_kinds_of_questions(world, service):
    world.decider("triage", service.url)

    async def use(_):
        found = await Decider("triage").ask({"title": "Disk full"}, QUESTIONS)
        assert (found["scriptable"].yes, found["topic"].choice, found["clarity"].score) == (0.93, "disk", 1.7)
        assert found["topic"].probabilities == {"disk": 0.8, "other": 0.2}
        assert found["clarity"].probabilities == {"vague": 0, "usable": 0.3, "precise": 0.7}
        with pytest.raises(TypeError, match="has a `choice` and no `yes`"):
            _ = found["topic"].yes

    await world.in_step(use)
    assert service.requests[-1] == {
        "path": "/v1/systemone",
        "model": "some/model",
        "state": {"title": "Disk full"},
        "questions": {
            "scriptable": {
                "type": "noul",
                "instructions": "Can a script solve it?",
                "criteria": {"true": "a script alone is enough"},
            },
            "topic": {
                "type": "choice",
                "instructions": "What is it about?",
                "criteria": {"disk": "storage", "other": None},
            },
            "clarity": {
                "type": "score",
                "instructions": "How clear is it?",
                "criteria": ["vague", "usable", "precise"],
            },
        },
    }


async def test_all_that_a_decider_answers_in_a_step_is_one_part_with_its_whole_cost(world, service):
    world.decider("triage", service.url)

    @step
    async def pipeline(ws):
        await asyncio.gather(*(Decider("triage").ask(f"Thread {n}", QUESTIONS) for n in range(200)))

    await world.run_one(pipeline)
    parts = Parts("item", Record(world.out).events()).parts
    [part] = [part for part in parts if part.number]
    assert (part.agent, len(part.replies[0].did)) == ("triage", 200)
    assert spent_by_agent(parts)["triage"].cost_usd == pytest.approx(0.0008)
    assert world.state.cost_usd == pytest.approx(0.0008)


async def test_a_key_at_the_end_of_what_the_record_shows_of_a_text_leaves_no_part_of_it(world, service):
    world.decider("triage", service.url)

    await world.in_step(lambda _: Decider("triage").ask("x" * 36 + f" {KEY}.", {"yes": YesNo("Is it one?")}))

    [event] = [event for event in Record(world.out).events() if event.kind == "decided"]
    assert KEY[:8] not in event.data["text"]


@pytest.mark.parametrize(
    ("name", "answer", "problem"),
    [
        ("scriptable", {"type": "refusal"}, 'did not answer the question "scriptable"'),
        ("topic", {"type": "choice", "choice": "network"}, "'network' is no answer to the question \"topic\""),
        ("clarity", {"type": "score", "score": 5}, '5 is no answer to the question "clarity"'),
        ("scriptable", {"type": "noul", "noul": 0.9, "error": "cut off"}, 'did not answer the question "scriptable"'),
        ("scriptable", {"type": "noul", "noul": None}, 'None is no answer to the question "scriptable"'),
        ("scriptable", {"type": "noul", "noul": False}, 'False is no answer to the question "scriptable"'),
        ("clarity", {"type": "noul", "noul": 1}, '1 is no answer to the question "clarity"'),
    ],
)
async def test_a_question_without_a_fitting_answer_is_an_error_and_never_a_no(world, service, name, answer, problem):
    world.decider("triage", service.url)
    service.answers[name] = answer

    async def use(_):
        with pytest.raises(MinicombError, match=problem):
            await Decider("triage").ask("Disk full", QUESTIONS)

    await world.in_step(use)
    [part] = [part for part in Parts("item", Record(world.out).events()).parts if part.number]
    assert (part.outcome, problem in part.error) == ("failed", True)
