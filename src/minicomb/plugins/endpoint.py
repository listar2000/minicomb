"""The built-in endpoint, for any service with an OpenAI-compatible chat completions API. If the service has decision
models, it asks them in the format that TypeSafe made and that others took over."""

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
from minicomb.protocols import (
    Answer,
    Choice,
    Completion,
    CompletionRequest,
    DecisionRequest,
    Decisions,
    Message,
    Question,
    Score,
    Usage,
    YesNo,
)
from minicomb.settings import DeciderSettings, LLMSettings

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

    def __init__(self, url: str, key: str | None = None, decisions_url: str = "") -> None:
        """`decisions_url` is where its decision models are, with the whole path."""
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
        self._decisions_url = decisions_url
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

    async def check(self, used: Collection[LLMSettings]) -> None:
        """Raise `SettingsError` when nothing answers, or when the service refuses a model of the LLMs and deciders in
        `used`. Where the list leaves a doubt, ask that model for a word. Ask each decision model a question, because
        few services list them, and that costs next to nothing."""
        for decider in [table for table in used if isinstance(table, DeciderSettings)]:
            await self._check_decider(decider)
        llms = [table for table in used if not isinstance(table, DeciderSettings)]
        doubts = await self.doubts([llm.model for llm in llms]) if llms else {}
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

    async def _check_decider(self, decider: DeciderSettings) -> None:
        question = {"yes": YesNo("Does it say yes?")}
        try:
            async with asyncio.timeout(CHECK_S):
                await self.decide(DecisionRequest(decider.model, "yes", question, decider.options))
        except (TransientError, TimeoutError) as error:  # Nothing there is a mistake, and the rest may pass.
            if isinstance(error.__cause__, httpx.ConnectError):
                raise SettingsError(str(error)) from error
        except MinicombError as error:
            said = " ".join(str(error).split())
            raise SettingsError(f'a decider cannot use the model "{decider.model}"\nIt says: {said}') from error

    async def _word(self, model: str, options: Mapping[str, Any]) -> None:
        await self.complete(CompletionRequest(model, (Message("user", "Say only: yes"),), options=options))

    async def complete(self, request: CompletionRequest, *, on_text: Callable[[str], None] | None = None) -> Completion:
        client = httpx.AsyncClient(verify=self._tls, headers=self._headers, timeout=httpx.Timeout(STALL_S, connect=30))
        sending = client.stream(
            "POST",
            f"{self.url}/chat/completions",
            json=_body(request),
            headers={"x-session-id": request.session} if request.session else {},
        )
        try:
            async with asyncio.timeout(ANSWER_S), client, sending as response:
                if response.is_error or "text/event-stream" not in response.headers.get("Content-Type", ""):
                    raise self._refusal(response, await response.aread())
                return await self._read(response, on_text)
        except (httpx.RequestError, TimeoutError) as error:
            raise self._lost(error) from error

    async def decide(self, request: DecisionRequest) -> Decisions:
        body = {
            "model": request.model,
            "state": request.about,
            "questions": {name: _asked(question) for name, question in request.questions.items()},
        }
        try:
            async with (
                asyncio.timeout(ANSWER_S),
                httpx.AsyncClient(verify=self._tls, headers=self._headers, timeout=STALL_S) as client,
            ):
                response = await client.post(self._decisions_url, json=body | dict(request.options))
        except (httpx.RequestError, TimeoutError) as error:
            raise self._lost(error) from error
        if response.is_error:
            raise self._refusal(response, response.content)
        try:
            told = response.json()
            if told.get("error"):
                raise self._refusal(response, response.content)
            answers = {name: _answer(told["answers"].get(name), each) for name, each in request.questions.items()}
            return Decisions({name: each for name, each in answers.items() if each}, _usage_of(told))
        except (ValueError, LookupError, TypeError, AttributeError):
            raise self._error("the answer is no decision; is the url right?", 400, response.text) from None

    def _lost(self, error: httpx.RequestError | TimeoutError) -> TransientError:
        if isinstance(error, httpx.ReadTimeout):
            return TransientError(f"the answer from {self.url} stalled: nothing came for {STALL_S} seconds")
        if isinstance(error, TimeoutError):
            return TransientError(f"the answer from {self.url} was not finished after {ANSWER_S} seconds")
        return TransientError(f"the connection to {self.url} failed: {str(error) or type(error).__name__}")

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
            return MinicombError(told)
        if wait_s is not None or status in (408, 409, 429) or status >= 500:
            return TransientError(told)
        return MinicombError(told)


@dataclass
class _Answer:
    """A completion whose chunks are still arriving."""

    text: str = ""
    usage: Usage = field(default_factory=Usage)
    finish: str | None = None
    halves: codecs.IncrementalDecoder = field(
        default_factory=lambda: codecs.getincrementaldecoder("utf-16-le")("replace")
    )
    """Joins a surrogate pair that a service split over two chunks. No other half can be sent back in the session."""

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
    if detail := failure.get("detail"):  # What TypeSafe says is a text, an object or a list there.
        return _reason(detail)
    # When a provider behind OpenRouter fails, the message only says so, and what the provider said is in `raw`.
    metadata = failure.get("metadata")
    said = (failure.get("message"), metadata.get("raw") if isinstance(metadata, dict) else metadata)
    return ": ".join(str(part) for part in said if part) or json.dumps(failure)


def _asked(question: Question) -> dict[str, Any]:
    if isinstance(question, YesNo):
        meant = {"true": question.yes, "false": question.no}
        criteria = {"criteria": {name: text for name, text in meant.items() if text}} if any(meant.values()) else {}
        return {"type": "noul", "instructions": question.question, **criteria}
    if isinstance(question, Choice):
        options = question.options
        told = options if isinstance(options, Mapping) else dict.fromkeys(options)
        return {
            "type": "choice",
            "instructions": question.question,
            "criteria": {name: text or None for name, text in told.items()},
        }
    return {"type": "score", "instructions": question.question, "criteria": [*question.levels]}


def _answer(told: Any, question: Question) -> Answer | None:
    """The answer, or None when there is none or the model refused. The levels of a score come by their number."""
    match told:
        case {"error": failure} if failure:
            return None
        case {"type": "noul", "noul": value}:
            return Answer("yes", value)
        case {"type": "choice", "choice": value}:
            return Answer("choice", value, told.get("probabilities") or {})
        case {"type": "score", "score": value} if isinstance(question, Score):
            of_levels = told.get("probabilities") or {}
            return Answer("score", value, {question.levels[int(n)]: each for n, each in of_levels.items()})
    return None


def _usage_of(told: Mapping[str, Any]) -> Usage:
    """What a decision spent. Vercel says the cost apart, and as a text."""
    usage = told.get("usage") or {}
    apart = (told.get("provider_metadata") or {}).get("gateway") or {}
    cost = usage.get("cost", apart.get("cost"))
    return Usage(
        input_tokens=usage.get("input_tokens") or 0,
        output_tokens=usage.get("output_tokens") or 0,
        cost_usd=None if cost is None else float(cost),
        cache_read_tokens=(usage.get("input_tokens_details") or {}).get("cached_tokens") or 0,
    )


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
