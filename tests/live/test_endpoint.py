"""The built-in endpoint against each service that minicomb supports."""

import json

import pytest

from minicomb import MinicombError, TransientError
from minicomb.plugins.endpoint import OpenAIEndpoint
from minicomb.protocols import CompletionRequest, Message
from tests.live.needs import SERVICES, Service

pytestmark = [pytest.mark.live, pytest.mark.timeout(180), pytest.mark.parametrize("service", SERVICES)]


@pytest.fixture
def endpoint(service: Service) -> OpenAIEndpoint:
    return OpenAIEndpoint(url=service.provider.url, key=service.key)


async def test_a_reply_is_streamed_and_its_use_is_counted(service, endpoint):
    pieces: list[str] = []
    request = CompletionRequest(service.model, (Message("user", "Count from 1 to 20, with commas."),))

    completion = await endpoint.complete(request, on_text=pieces.append)

    assert "19, 20" in completion.text
    assert "".join(pieces) == completion.text
    assert len(pieces) > 1
    assert completion.usage.input_tokens > 0
    assert completion.usage.output_tokens > 0
    assert (completion.usage.cost_usd is not None) == service.says_cost


async def test_a_reply_follows_a_json_schema(service, endpoint):
    schema = {
        "type": "object",
        "properties": {"capital": {"type": "string"}, "letters": {"type": "integer"}},
        "required": ["capital", "letters"],
        "additionalProperties": False,
    }
    question = Message("user", "What is the capital of Norway, and how many letters has its name?")

    completion = await endpoint.complete(CompletionRequest(service.model, (question,), schema=schema))

    assert json.loads(completion.text) == {"capital": "Oslo", "letters": 4}


async def test_a_wrong_key_is_not_worth_retrying(service):
    endpoint = OpenAIEndpoint(url=service.provider.url, key="wrong")

    with pytest.raises(MinicombError) as error:
        await endpoint.complete(CompletionRequest(service.model, (Message("user", "Hello"),)))

    assert not isinstance(error.value, TransientError)
