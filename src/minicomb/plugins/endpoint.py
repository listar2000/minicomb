"""The built-in endpoint, for any service with an OpenAI-compatible chat completions API."""

from __future__ import annotations

import asyncio
import codecs
import json
import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx

from minicomb.errors import MinicombError, SettingsError, TransientError, instead
from minicomb.protocols import Completion, CompletionRequest, Message, Usage
from minicomb.settings import LLMSettings

CHECK_S = 10
LONG_WAIT_S = 10 * 60
"""When a service says to come back later than this, trying again now is no use."""
STALL_S = 5 * 60
ANSWER_S = 60 * 60
REASON_LENGTH = 1000
"""How much of a service's explanation goes into an error. Some answer with a whole web page."""


class OpenAIEndpoint:
    """Sends requests to `<url>/chat/completions` and reads the streamed answer.

    An answer has stalled when nothing arrives for five minutes. The signs of life that a service sends while a model
    thinks count as something, so an answer also has an hour in all.
    """

    def __init__(self, url: str, key: str | None = None) -> None:
        try:
            address = httpx.URL(url)
        except httpx.InvalidURL:
            address = httpx.URL()
        if address.scheme not in ("http", "https") or not address.host:
            raise SettingsError(f'the url of a provider looks like https://host/v1, but this one is "{url}"')
        # The HTTP client would refuse such a key too, with an error that shows it.
        if key and not re.fullmatch("[!-~]+", key):
            raise SettingsError("the key of a provider has a space, a line break or a letter that no key can have")
        self.url = url.rstrip("/")
        self.key = key
        self._headers = {"Authorization": f"Bearer {key}"} if key else {}
        # Making this takes long enough to hold up the event loop, so the requests share it.
        self._tls = httpx.create_ssl_context()

    async def doubts(self, models: Collection[str]) -> dict[str, str]:
        """What speaks against some of `models`, by the service's own list. It is no proof, because a service may take
        a model that is not in its list, or a key that does not open the list. One without a list gives no doubts.

        Raise `SettingsError` when nothing answers.
        """
        try:
            async with httpx.AsyncClient(verify=self._tls, headers=self._headers, timeout=CHECK_S) as client:
                response = await client.get(f"{self.url}/models")
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            raise SettingsError(f"nothing answers at {self.url}: {str(error) or 'it took too long'}") from error
        except httpx.RequestError:
            return {}
        if response.status_code == 401:
            return dict.fromkeys(models, "it does not show its list of models to this key")
        known = _models_in(response)
        unknown = [model for model in models if known and model not in known]
        return {model: f'it does not list the model "{model}"; {instead(model, known)}' for model in unknown}

    async def check(self, llms: Collection[LLMSettings]) -> None:
        """Raise `SettingsError` when nothing answers, or when the service refuses the model of one of `llms`. Where the
        list leaves a doubt, ask that model for a word."""
        doubts = await self.doubts([llm.model for llm in llms])
        for llm in llms:
            if llm.model not in doubts:
                continue
            try:
                async with asyncio.timeout(CHECK_S):
                    await self._word(llm.model, llm.options)
            except (TransientError, TimeoutError):  # No mistake in the settings, and it may pass until the run asks.
                continue
            except MinicombError as error:
                said = " ".join(str(error).split())  # The command line prints an indented line as a command.
                raise SettingsError(f"{doubts[llm.model]}\nIt says: {said}") from error

    async def outage(self, model: str, options: Mapping[str, Any], *, from_sandbox: bool) -> str | None:
        """What the service says if it refuses everyone who asks `model`, for example because a plan is used up. None if
        the model answers, or if what is wrong may be about this one request.

        Raise `TransientError` when it may just be a bad moment. With `from_sandbox`, the question is whether the model
        answers someone in a sandbox. That one may reach an address that this machine does not, so then a connection
        that fails here proves nothing.
        """
        try:
            async with asyncio.timeout(STALL_S):
                await self._word(model, options)
        except TimeoutError as error:
            raise TransientError(f"{self.url} gave no answer within {STALL_S} seconds") from error
        except _Closed as error:
            return str(error)
        except TransientError as error:
            if from_sandbox and isinstance(error.__cause__, (httpx.ConnectError, httpx.ConnectTimeout)):
                return None
            raise
        except MinicombError:
            return None
        return None

    async def _word(self, model: str, options: Mapping[str, Any]) -> None:
        await self.complete(CompletionRequest(model, (Message("user", "Say only: yes"),), options=options))

    async def complete(self, request: CompletionRequest, *, on_text: Callable[[str], None] | None = None) -> Completion:
        client = httpx.AsyncClient(verify=self._tls, headers=self._headers, timeout=httpx.Timeout(STALL_S, connect=30))
        url = f"{self.url}/chat/completions"
        try:
            async with asyncio.timeout(ANSWER_S), client, client.stream("POST", url, json=_body(request)) as response:
                if response.is_error or "text/event-stream" not in response.headers.get("Content-Type", ""):
                    raise self._refusal(response, await response.aread())
                return await self._read(response, on_text)
        except httpx.ReadTimeout as error:
            raise TransientError(f"the answer from {self.url} stalled: nothing came for {STALL_S} seconds") from error
        except TimeoutError as error:
            raise TransientError(f"the answer from {self.url} was not finished after {ANSWER_S} seconds") from error
        except httpx.RequestError as error:
            what = str(error) or type(error).__name__
            raise TransientError(f"the connection to {self.url} failed: {what}") from error

    async def _read(self, response: httpx.Response, on_text: Callable[[str], None] | None) -> Completion:
        answer = _Answer()
        rest = b""
        async for part in response.aiter_bytes():
            # `aiter_lines` would also split at characters that a JSON text may hold, such as U+2028.
            *lines, rest = (rest + part).split(b"\n")
            for line in lines:
                data = line[5:].strip() if line.startswith(b"data:") else b""
                if not data:
                    continue
                if data == b"[DONE]":
                    return answer.completion()
                try:
                    chunk = json.loads(data)
                except ValueError:
                    chunk = None
                if not isinstance(chunk, dict):
                    raise self._error("the answer is broken", 500, data.decode(errors="replace"))
                if failure := _failure_in(chunk):
                    raise self._error("the answer broke off", _status_of(failure), failure)
                if (text := answer.add(chunk)) and on_text:
                    on_text(text)
        return answer.completion()

    def _refusal(self, response: httpx.Response, content: bytes) -> MinicombError:
        """The error for a response that is not a stream."""
        try:
            body = json.loads(content)
        except ValueError:
            body = content.decode(errors="replace")
        failure = body.get("error", body) if isinstance(body, dict) else body
        if response.is_error:
            what = f"HTTP {response.status_code}"
            return self._error(what, response.status_code, failure, wait_s=_wait_in(response))
        if isinstance(body, dict) and "error" in body:
            return self._error("no answer", _status_of(failure), failure)
        return self._error(f"HTTP {response.status_code} without a stream; is the url right?", 400, failure)

    def _error(self, what: str, status: int, failure: Any, *, wait_s: float | None = None) -> MinicombError:
        """`wait_s` is for how long the service wants no more requests, if it says so. It then expects the same request
        to work, whatever the status."""
        reason = _reason(failure)
        if self.key:  # Some services repeat a key that they refuse.
            reason = reason.replace(self.key, "[secret]")
        if wait_s and wait_s > LONG_WAIT_S:
            what += f", come back in {timedelta(seconds=round(wait_s))}"
        told = f"{self.url}: {what}: {reason[:REASON_LENGTH]}"
        if wait_s and wait_s > LONG_WAIT_S:
            return _Closed(told)
        if wait_s is not None or status in (408, 409, 429) or status >= 500:
            return TransientError(told)
        return (_Closed if status in (401, 402, 403) else MinicombError)(told)


class _Closed(MinicombError):
    """The service refuses more than this one request: the key is not good, no money or plan is left, or it says to come
    back much later."""


@dataclass
class _Answer:
    """A completion whose chunks are still arriving."""

    text: str = ""
    usage: Usage = field(default_factory=Usage)
    finish: str | None = None
    halves: codecs.IncrementalDecoder = field(
        default_factory=lambda: codecs.getincrementaldecoder("utf-16-le")("replace")
    )
    """Joins a surrogate pair that a service split over two chunks. No other half can be sent back in the chat."""

    def add(self, chunk: Mapping[str, Any]) -> str:
        """Take in one chunk, and return the text in it."""
        if usage := chunk.get("usage"):
            of_input = usage.get("prompt_tokens_details") or {}
            self.usage = Usage(
                input_tokens=usage.get("prompt_tokens") or 0,
                output_tokens=usage.get("completion_tokens") or 0,
                cost_usd=usage.get("cost"),
                cache_read_tokens=of_input.get("cached_tokens") or 0,
                cache_write_tokens=of_input.get("cache_write_tokens") or 0,
            )
        text = ""
        for choice in chunk.get("choices") or ():
            self.finish = choice.get("finish_reason") or self.finish
            delta = choice.get("delta") or {}
            text += self.halves.decode((delta.get("content") or "").encode("utf-16-le", "surrogatepass"))
        self.text += text
        return text

    def completion(self) -> Completion:
        if self.finish in (None, "error"):
            raise TransientError("the answer ended before it was complete")
        if self.finish == "content_filter":
            raise MinicombError("the service's content filter stopped the answer")
        return Completion(self.text, self.usage, cut=self.finish == "length")


def _models_in(response: httpx.Response) -> list[str]:
    try:
        return [model["id"] for model in response.json()["data"]]
    except (ValueError, LookupError, TypeError):
        return []


def _wait_in(response: httpx.Response) -> float | None:
    """For how many seconds a service wants no more requests, if it says so. It may give a date, which counts as 0."""
    said = response.headers.get("Retry-After")
    return None if said is None else float(said) if said.isdecimal() else 0


def _failure_in(chunk: Mapping[str, Any]) -> Any:
    """What went wrong after the stream had begun, if this chunk says so."""
    return chunk.get("error") or next((c["error"] for c in chunk.get("choices") or () if c.get("error")), None)


def _status_of(failure: Any) -> int:
    """The HTTP status that a failure would have had. Without one it is the service's fault: it took the request."""
    if not isinstance(failure, dict):
        return 500
    code = str(failure.get("code"))
    if code.isdecimal():
        return int(code)
    # Amazon Bedrock starts a stream before it looks at the request, and then refuses it with OpenAI's word for that.
    return 400 if failure.get("type") == "invalid_request_error" else 500


def _reason(failure: Any) -> str:
    if not isinstance(failure, dict):
        return str(failure)
    # When a provider behind OpenRouter fails, the message only says so, and what the provider said is in `raw`.
    metadata = failure.get("metadata")
    said = (failure.get("message"), metadata.get("raw") if isinstance(metadata, dict) else metadata)
    return ": ".join(str(part) for part in said if part) or json.dumps(failure)


def _body(request: CompletionRequest) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": request.model,
        "messages": [{"role": message.role, "content": message.text} for message in request.messages],
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if request.schema is not None:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "reply", "schema": request.schema}}
    return body | dict(request.options)
