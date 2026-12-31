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

CACHES_CLAUDE = {
    "vercel": {"providerOptions": {"gateway": {"caching": "auto"}}},
    "openrouter": {"cache_control": {"type": "ephemeral"}},
}
"""The options with which an LLM with a Claude model gets a cache, as the page of each provider says."""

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
    session = uuid4().hex
    messages = (Message("user", f"{session}: " + "The heron waits by the river. " * 500 + "Say only: yes"),)
    options = CACHES_CLAUDE[service.provider.name] if "claude" in service.model else {}
    server = relay(tmp_path, service.provider.url, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    endpoint = OpenAIEndpoint(
        url=f"http://127.0.0.1:{server.server_port}/v1", key=service.key, service=service.provider.name
    )
    company = ""
    try:
        for _ in range(4):
            request = CompletionRequest(service.model, messages, options=options, session=session, company=company)
            completion = await endpoint.complete(request)
            company = completion.company
            messages += (Message("assistant", completion.text), Message("user", "Say it again."))
    finally:
        server.shutdown()
        server.server_close()

    answers = [json.loads(line) for line in (tmp_path / "answers.jsonl").read_text().splitlines()]
    print(*answers, sep="\n")
    assert [answer["session"] for answer in answers] == [session] * 4
    assert [answer["company"] for answer in answers] == [company] * 4
    assert company
    # Not all of them, because even the same company may miss its cache.
    assert any(answer["cached"] > answer["input"] / 2 for answer in answers[1:])


async def test_a_wrong_key_is_not_worth_retrying(service):
    endpoint = OpenAIEndpoint(url=service.provider.url, key="wrong")

    with pytest.raises(MinicombError) as error:
        await endpoint.complete(CompletionRequest(service.model, (Message("user", "Hello"),)))

    assert not isinstance(error.value, TransientError)
