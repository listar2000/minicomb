"""What a run says about its cost when the service says nothing, as a proxy in front of a subscription plan does."""

import pytest

from minicomb import LLM, Agent, step
from minicomb.engine.prices import price_of
from minicomb.engine.record import open_record
from minicomb.protocols import Completion, TurnEvent, Usage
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
    assert price_of(REQUEST, "claude-opus-5-6[1m]") == price_of(REQUEST, "claude-opus-5-6")
    assert price_of(REQUEST, f"openai.{KNOWN}", "bedrock")


@pytest.mark.parametrize(
    "name", ["", "some/bird", "gpt-99", f"{KNOWN}-bird", "claude-haiku-5-5-max", f"openai.{KNOWN}"]
)
def test_no_model_gets_the_price_of_another(name):
    assert price_of(REQUEST, name) is None


def test_what_was_in_the_cache_costs_less():
    whole, cached = price_of(REQUEST, KNOWN), price_of(Usage(10_000, 1_000, cache_read_tokens=9_000), KNOWN)
    assert whole and cached and cached < whole / 2
    assert price_of(Usage(10, 1, cache_read_tokens=11), KNOWN) is None, "these numbers cannot be"


def test_many_short_requests_do_not_cost_as_much_as_a_long_one():
    long, many = Usage(1_000_000, 100_000), Usage(1_000_000, 100_000, is_sum=True)
    short = price_of(REQUEST, KNOWN)
    assert short
    assert price_of(many, KNOWN) == pytest.approx(100 * short)
    assert (price_of(long, KNOWN) or 0) > 150 * short


@pytest.mark.parametrize(
    ("said", "service", "estimated"),
    [
        (Usage(100, 20, 0.25), "", False),
        (Usage(100, 20, 0.25, from_price_list=True), "", True),
        (Usage(100, 20, 0.25, from_price_list=True), "vercel", False),
        (Usage(100, 20), "", True),
        (Usage(100, 20), "vercel", True),
    ],
    ids=["the service says it", "a list says it", "the list of that service", "nobody says it", "nor there"],
)
async def test_a_cost_that_the_service_did_not_say_is_an_estimate(world, monkeypatch, said, service, estimated):
    async def complete(self, request, *, on_text=None):
        return Completion("Done.", said)

    async def read(self, output):
        yield TurnEvent("usage", usage=said)
        yield TurnEvent("reply", "Done.")

    @step
    async def pipeline(ws):
        await Agent("writer").chat(ws).say("Write.")
        await LLM("judge").ask("Is it good?")

    monkeypatch.setattr(ProviderSettings, "service", service)
    monkeypatch.setattr(FakeEndpoint, "complete", complete)
    monkeypatch.setattr(FakeHarness, "read", read)
    world.agent("writer", model=f"writer/{KNOWN}")
    world.llm("judge", [], model=f"judge/{KNOWN}")
    assert (await world.run_one(pipeline)).status == "done"

    spent = world.state.spent
    assert spent.cost_usd == pytest.approx(2 * (said.cost_usd or price_of(said, KNOWN)))
    assert (spent.some_cost_estimated, spent.some_cost_unknown) == (estimated, False)
    assert world.state.without_price == []


async def test_a_model_without_a_price_is_named_and_its_tokens_are_counted(world, monkeypatch):
    async def read(self, output):
        yield TurnEvent("usage", usage=Usage(100, 20))
        yield TurnEvent("reply", "Done.")

    @step
    async def pipeline(ws):
        for name in "writer", "painter", "painter":
            await Agent(name).chat(ws).say("Work.")

    monkeypatch.setattr(FakeHarness, "read", read)
    world.agent("writer", model=f"writer/{KNOWN}")
    world.agent("painter", model="painter/bird")
    await world.run_one(pipeline)

    state = open_record(world.out).state()
    assert state.without_price == ["painter/bird"]
    assert (state.tokens, state.cost_usd) == (360, price_of(Usage(100, 20), KNOWN))
    assert (state.spent.some_cost_estimated, state.spent.some_cost_unknown) == (True, True)
