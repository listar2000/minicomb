# Connect a service with an API of its own

For anyone whose service has no OpenAI-compatible API. You write an endpoint: a class with the method `complete`, which sends one request to the service and returns the answer. It keeps `url` and `key` as attributes. The reference of [`Endpoint`](../../api/plugins.md#class-endpoint) has every rule.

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
[provider.plain]
use = "my_plugins:PlainEndpoint"
url = "https://models.example/answer"
key_env = "MODELS_KEY"

[llm.editor]
model = "plain:your-model"
```

This table can be in the `minicomb.toml` of a run or in the [file of your machine](README.md#the-providers-of-your-machine). It can also have `options`, which become arguments of the class.

[Plug-ins](../README.md#use-your-own) says where minicomb looks for the file.

It leaves out streaming, so the page of the run shows a reply only when it is whole. It does not say whether the output limit cut a reply off, or what a request cost, so minicomb [estimates that](README.md#what-it-costs).

## Decision models

For a service with decision models, the class has the method `decide`, beside `complete` or without it. It gets all questions about a text and returns the answers by their names. This is one for a service that only knows questions with yes and no:

```python
from minicomb import Answer
from minicomb.protocols import Decisions


class PlainDecisions:
    def __init__(self, url, key=None):
        self.url, self.key = url, key

    async def decide(self, request):
        asked = {name: question.question for name, question in request.questions.items()}
        told = await self.send({"model": request.model, "text": request.about, "asked": asked})
        return Decisions({name: Answer("yes", probability) for name, probability in told.items()})
```

`send` stands for the request, with the same errors as above. Leave out an answer that the service refused: minicomb then raises an error, because a refusal is not a "no".

## Who uses it

An LLM, such as the judge of a rubric, goes through `complete`, and a [decider](../../write/deciders.md) through `decide`. An agent does not: its [harness](../harnesses/README.md) runs a program that sends its own requests to `url` with `key`, in the API that this program knows. So for a service with an API of its own, agents need [a harness of your own](../harnesses/custom.md) too.
