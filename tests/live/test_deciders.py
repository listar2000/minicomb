"""A decider at each service that has decision models."""

import os

import pytest

from minicomb import Choice, Score, YesNo
from minicomb.plugins.endpoint import OpenAIEndpoint
from minicomb.protocols import DecisionRequest
from minicomb.providers import ProviderSettings
from tests.live.needs import needs

MODELS = {"vercel": "typesafe-ai/jev-1.16.0", "openrouter": "typesafe/jev-1.16", "typesafe": "jev-1.16.0"}
PROVIDERS = {name: ProviderSettings(name).completed() for name in MODELS}


@pytest.mark.live
@pytest.mark.parametrize("name", [pytest.param(name, marks=needs(p.key_env or "")) for name, p in PROVIDERS.items()])
async def test_a_decider_answers_all_kinds_of_questions_and_its_use_is_counted(name):
    provider = PROVIDERS[name]
    endpoint = OpenAIEndpoint(provider.url, os.environ[provider.key_env or ""], provider.decisions_url)
    questions = {
        "disk": YesNo("Is it about a disk?", yes="a disk or its files", no="anything else"),
        "topic": Choice("What is broken?", {"disk": "", "network": "", "other": "none of these"}),
        "clear": Score("How clear is it?", ["nobody can tell what is meant", "usable", "says all that matters"]),
    }

    made = await endpoint.decide(DecisionRequest(MODELS[name], "The disk of my server is full.", questions))

    assert made.answers["disk"].yes > 0.9
    assert made.answers["topic"].choice == "disk"
    assert made.answers["topic"].probabilities.keys() == {"disk", "network", "other"}
    assert 0 <= made.answers["clear"].score <= 2
    assert made.usage.input_tokens > 0
    assert (made.usage.cost_usd is not None) == (name != "typesafe")
