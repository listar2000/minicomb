"""The built-in endpoint against each service that minicomb supports."""

import json
import threading
from uuid import uuid4

import pytest

from minicomb import MinicombError, TransientError
from minicomb.plugins.endpoint import OpenAIEndpoint
from minicomb.protocols import CompletionRequest, Message
from tests.live.needs import BEDROCK, SERVICES, Service
from tests.live.relay import relay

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


async def test_a_session_stays_with_the_company_that_has_it_in_its_cache(service, tmp_path):
    if service is BEDROCK:
        pytest.skip("Amazon runs all of its models itself")
    server = relay(tmp_path, service.provider.url, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    endpoint = OpenAIEndpoint(url=f"http://127.0.0.1:{server.server_port}/v1", key=service.key)
    session = uuid4().hex
    messages = (Message("user", f"{session}: " + "The heron waits by the river. " * 500 + "Say only: yes"),)
    for _ in range(4):
        completion = await endpoint.complete(CompletionRequest(service.model, messages, session=session))
        messages += (Message("assistant", completion.text), Message("user", "Say it again."))
    server.shutdown()

    answers = [json.loads(line) for line in (tmp_path / "answers.jsonl").read_text().splitlines()]
    print(*answers, sep="\n")
    assert len({answer["company"] for answer in answers}) == 1
    if "claude" not in service.model:  # Its companies cache only what a request marks.
        assert any(answer["cached"] > answer["input"] / 2 for answer in answers)


async def test_a_wrong_key_is_not_worth_retrying(service):
    endpoint = OpenAIEndpoint(url=service.provider.url, key="wrong")

    with pytest.raises(MinicombError) as error:
        await endpoint.complete(CompletionRequest(service.model, (Message("user", "Hello"),)))

    assert not isinstance(error.value, TransientError)
