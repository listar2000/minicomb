"""What a run says about its cost when the service says nothing, as a proxy in front of a subscription plan does."""

import asyncio
import json

import pytest

from minicomb import LLM, Agent, step
from minicomb.cli import main
from minicomb.engine.prices import price_of
from minicomb.engine.record import Record
from minicomb.protocols import Completion, ReplyEvent, Usage
from minicomb.providers import ProviderSettings
from tests.support.fakes import FakeEndpoint, FakeHarness

REQUEST = Usage(10_000, 1_000)
KNOWN = "gpt-6.3-astra"


def test_the_price_of_a_model_is_found_under_the_names_that_services_give_it():
    """The numbers themselves are those of the package, and change with it."""
    price = price_of(REQUEST, KNOWN)
    assert price
    for name in (f"openai/{KNOWN}", f"{KNOWN}-high", f"{KNOWN}(xhigh)", f"openai/{KNOWN}-low"):
        assert price_of(REQUEST, name) == price
    assert price_of(REQUEST, "claude-haiku-5.5") == price_of(REQUEST, "claude-haiku-5-5")
    for name in ("claude-opus-5-5[1m]", "claude-opus-5-5@default"):
        assert price_of(REQUEST, name) == price_of(REQUEST, "claude-opus-5-5")
    assert price_of(REQUEST, "deepseek/deepseek-v4-flash-0731") == price_of(REQUEST, "deepseek-v4-flash")
    assert price_of(REQUEST, "openai/gpt-5.2-codex") == price_of(REQUEST, "gpt-5.2"), "one model with two names"
    for name in ("gemini-3.1-flash-lite-preview", "mistral/magistral-medium-latest", "mixtral-8x7b-instruct"):
        assert price_of(REQUEST, name), name
    for name in (
        f"openai.{KNOWN}",
        "us.anthropic.claude-opus-5-6",
        "anthropic.claude-opus-4-8",
        "anthropic.claude-haiku-4-5-20251001-v1:0",
        "openai.gpt-oss-120b-1:0",
    ):
        assert price_of(REQUEST, name, "bedrock"), name


@pytest.mark.parametrize(
    ("name", "service"),
    [
        ("", ""),
        ("some/bird", ""),
        ("gpt-99", ""),
        (f"{KNOWN}-bird", ""),
        ("claude-haiku-5-5-max", ""),
        ("anthropic/claude-opus-5.5-fast", ""),
        ("claude-opus-5.6:batch", ""),
        ("~google/gemini-flash-latest", ""),
        ("openrouter/~google/gemini-flash-latest", ""),
        ("DeepSeek-R1-Distill-Llama-8B", ""),
        (f"openai.{KNOWN}", ""),
        ("us.anthropic.claude-opus-5-6-fast", "bedrock"),
    ],
)
def test_no_model_gets_the_price_of_another(name, service):
    assert price_of(REQUEST, name, service) is None


def test_what_was_read_from_the_cache_costs_less_and_what_was_written_to_it_more():
    model = "claude-opus-5-6"
    read = Usage(10_000, 1_000, cache_read_tokens=9_000)
    whole, cached = price_of(REQUEST, model), price_of(read, model)
    written = price_of(Usage(10_000, 1_000, cache_write_tokens=9_000), model)
    assert whole and cached and written
    assert cached < whole < written
    assert price_of(Usage(1_000, 1_000, cache_read_tokens=9_000), model) == cached, "counted beside the input"


def test_many_short_requests_do_not_cost_as_much_as_a_long_one():
    long, many = Usage(1_000_000, 100_000), Usage(1_000_000, 100_000, is_sum=True)
    short = price_of(REQUEST, KNOWN)
    assert short
    assert price_of(many, KNOWN) == pytest.approx(100 * short)
    assert (price_of(long, KNOWN) or 0) > 150 * short


@pytest.mark.parametrize(
    ("said", "estimated"),
    [(Usage(100, 20, 0.25), False), (Usage(100, 20, 0.25, is_estimate=True), True), (Usage(100, 20), True)],
    ids=["the service says it", "a list says it", "nobody says it"],
)
async def test_a_cost_that_the_service_did_not_say_is_an_estimate(world, monkeypatch, said, estimated):
    async def complete(self, request, *, on_text=None):
        return Completion("Done.", said)

    async def read(self, output):
        yield ReplyEvent("usage", usage=said)
        yield ReplyEvent("done", "Done.")

    @step
    async def pipeline(ws):
        await Agent("writer").session(ws).say("Write.")
        await LLM("judge").ask("Is it good?")

    monkeypatch.setattr(FakeEndpoint, "complete", complete)
    monkeypatch.setattr(FakeHarness, "read", read)
    world.agent("writer", model=f"writer/{KNOWN}")
    world.llm("judge", [], model=f"judge/{KNOWN}")
    assert (await world.run_one(pipeline)).status == "done"

    spent = world.state.spent
    assert spent.cost_usd == pytest.approx(2 * (said.cost_usd or price_of(said, KNOWN)))
    assert (spent.some_cost_estimated, spent.some_cost_unknown) == (estimated, False)
    assert world.state.without_price == []


@pytest.mark.parametrize("answers", [("early", "late"), ("early", "lost")])
async def test_the_service_is_asked_for_a_cost_that_the_program_left_out(world, monkeypatch, answers):
    asked = []

    async def service(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        request = (await reader.readuntil(b"\r\n\r\n")).decode()
        asked.append(answer := request.split()[1].removeprefix("/costs?id="))
        known = answer == "early" or (answer == "late" and asked.count("late") > 1)
        body = json.dumps({"data": {"total_cost": 0.25}} if known else {"error": "no such answer"})
        head = f"HTTP/1.1 {200 if known else 404} X\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
        writer.write((head + body).encode())
        writer.close()

    async def read(self, output):
        yield ReplyEvent("usage", usage=Usage(100, 20, is_sum=True, answers=answers))
        yield ReplyEvent("done", "Done.")

    @step
    async def pipeline(ws):
        await Agent("writer").session(ws).say("Write.")

    monkeypatch.setattr(FakeHarness, "read", read)
    monkeypatch.setattr("minicomb.engine.prices._AGAIN_S", 0.01)
    monkeypatch.setattr("minicomb.engine.prices._ENOUGH_S", 1)
    world.agent("writer", model=f"writer/{KNOWN}")
    async with await asyncio.start_server(service, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setattr(ProviderSettings, "costs_url", f"http://127.0.0.1:{port}/costs")
        await world.run_one(pipeline)

    spent = world.state.spent
    if "lost" in answers:
        assert (spent.cost_usd, spent.some_cost_estimated) == (price_of(Usage(100, 20), KNOWN), True)
    else:
        assert (spent.cost_usd, spent.some_cost_estimated) == (0.5, False)


async def test_a_model_without_a_price_is_named_and_its_tokens_are_counted(world, monkeypatch, capsys):
    spent = Usage(100, 20, cache_read_tokens=60, cache_write_tokens=30)

    async def read(self, output):
        yield ReplyEvent("usage", usage=spent)
        yield ReplyEvent("done", "Done.")

    @step
    async def pipeline(ws):
        for name in "writer", "painter", "painter":
            await Agent(name).session(ws).say("Work.")

    monkeypatch.setattr(FakeHarness, "read", read)
    world.agent("writer", model=f"writer/{KNOWN}")
    world.agent("painter", model="painter/bird")
    await world.run_one(pipeline)

    record = Record(world.out)
    [first, *_] = [event.data for event in record.events() if event.kind == "usage"]
    assert (first["cache_read_tokens"], first["cache_write_tokens"]) == (60, 30)
    state = record.state()
    assert state.without_price == ["painter/bird"]
    assert (state.tokens, state.cost_usd) == (360, price_of(spent, KNOWN))
    assert (state.spent.some_cost_estimated, state.spent.some_cost_unknown) == (True, True)
    assert main(["show", "--json", "--records", str(world.records)]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert (shown["without_price"], shown["some_cost_estimated"]) == (["painter/bird"], True)
    for name in world.out.name, "item":
        assert main(["show", name, "--records", str(world.records)]) == 0
        told = " ".join(capsys.readouterr().out.split())
        assert "The + means that more may have been spent: no price is known for painter/bird." in told
