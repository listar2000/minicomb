# Write your own endpoint

For anyone whose service has no OpenAI-compatible API. An endpoint is a class with the method `complete`, which answers one request. It keeps `url` and `key` as attributes. The docstring of `Endpoint` in [`protocols.py`](../../src/minicomb/protocols.py) is the specification.

This one connects a service that takes the messages as JSON and answers with a text:

```python
# my_plugins.py
import httpx

from minicomb import MinicombError, TransientError
from minicomb.protocols import Completion, Usage


class PlainEndpoint:
    def __init__(self, url, key=None):
        self.url, self.key = url, key
        self.headers = {"Authorization": f"Bearer {key}"} if key else {}

    async def complete(self, request, *, on_text=None):
        messages = [{"role": message.role, "text": message.text} for message in request.messages]
        question = {"model": request.model, "messages": messages, "schema": request.schema, **request.options}
        try:
            async with httpx.AsyncClient(timeout=600) as client:
                response = await client.post(self.url, json=question, headers=self.headers)
        except httpx.RequestError as error:
            raise TransientError(f"{self.url} did not answer: {type(error).__name__}") from error
        if response.status_code == 429 or response.status_code >= 500:
            raise TransientError(f"{self.url} cannot answer now: HTTP {response.status_code}")
        if response.is_error:
            raise MinicombError(f"{self.url} refused the request: HTTP {response.status_code}")
        answer = response.json()
        if on_text:
            on_text(answer["text"])
        return Completion(answer["text"], usage=Usage(answer["input_tokens"], answer["output_tokens"]))
```

```toml
[endpoint.default]
use = "my_plugins:PlainEndpoint"
url = "https://models.example/answer"
key_env = "MODELS_KEY"
```

[Plug-ins](../plugins.md#use-your-own) says where minicomb looks for the file.

It leaves out streaming, so the display shows a reply only when it is whole. It does not say what a request cost, or whether the output limit cut a reply off. It also ignores the tools in a request, which only a harness sends.

## Who uses it

An LLM, such as the judge of a rubric, always goes through `complete`. An agent does only if its harness calls `complete`. The built-in [harnesses](../harnesses/README.md) run programs that send their own requests to `url`, in the API that each program knows. So for a service with an API of its own, agents need [a harness of your own](../harnesses/custom.md) too.
