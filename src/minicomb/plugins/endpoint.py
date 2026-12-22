"""The built-in endpoint, for any service with an OpenAI-compatible chat completions API."""

from __future__ import annotations

import asyncio
import codecs
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx

from minicomb.errors import MinicombError, SettingsError, TransientError
from minicomb.protocols import Completion, CompletionRequest, Message, ToolCall, Usage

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
            raise SettingsError(f'the url of an endpoint looks like https://host/v1, but this one is "{url}"')
        # The HTTP client would refuse such a key too, with an error that shows it.
        if key and not re.fullmatch("[!-~]+", key):
            raise SettingsError("the key of an endpoint has a space, a line break or a letter that no key can have")
        self.url = url.rstrip("/")
        self.key = key
        self._headers = {"Authorization": f"Bearer {key}"} if key else {}
        # Making this takes long enough to hold up the event loop, so the requests share it.
        self._tls = httpx.create_ssl_context()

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
            # A service that says when to come back expects the same request to work then, whatever the status.
            come_back = "Retry-After" in response.headers
            return self._error(f"HTTP {response.status_code}", response.status_code, failure, come_back=come_back)
        if isinstance(body, dict) and "error" in body:
            return self._error("no answer", _status_of(failure), failure)
        return self._error(f"HTTP {response.status_code} without a stream; is the url right?", 400, failure)

    def _error(self, what: str, status: int, failure: Any, *, come_back: bool = False) -> MinicombError:
        transient = come_back or status in (408, 409, 429) or status >= 500
        reason = _reason(failure)
        if self.key:  # Some services repeat a key that they refuse.
            reason = reason.replace(self.key, "[secret]")
        return (TransientError if transient else MinicombError)(f"{self.url}: {what}: {reason[:REASON_LENGTH]}")


@dataclass
class _Call:
    """A tool call whose pieces are still arriving."""

    index: int | None
    id: str = ""
    name: str = ""
    arguments: str = ""


@dataclass
class _Answer:
    """A completion whose chunks are still arriving."""

    text: str = ""
    thoughts: dict[str, str] = field(default_factory=dict)
    """What the model thought, by the name of the field that brought it."""
    details: list[dict[str, Any]] | None = None
    """The same as a list of parts, from services that give one. A part may hold a signature or be encrypted."""
    calls: list[_Call] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    finish: str | None = None
    halves: codecs.IncrementalDecoder = field(
        default_factory=lambda: codecs.getincrementaldecoder("utf-16-le")("replace")
    )
    """Joins a surrogate pair that a service split over two chunks. No other half can be sent back in the chat."""

    def add(self, chunk: Mapping[str, Any]) -> str:
        """Take in one chunk, and return the text in it."""
        if usage := chunk.get("usage"):
            self.usage = Usage(usage.get("prompt_tokens") or 0, usage.get("completion_tokens") or 0, usage.get("cost"))
        text = ""
        for choice in chunk.get("choices") or ():
            self.finish = choice.get("finish_reason") or self.finish
            delta = choice.get("delta") or {}
            text += self.halves.decode((delta.get("content") or "").encode("utf-16-le", "surrogatepass"))
            for name in ("reasoning_content", "reasoning"):
                if isinstance(thought := delta.get(name), str):
                    self.thoughts[name] = self.thoughts.get(name, "") + thought
            if isinstance(pieces := delta.get("reasoning_details"), list):
                self.details = self.details or []
                for piece in pieces:
                    _add_detail(self.details, piece)
            for piece in delta.get("tool_calls") or ():
                function = piece.get("function") or {}
                index, id, name = piece.get("index"), piece.get("id") or "", function.get("name") or ""
                call = next((call for call in reversed(self.calls) if call.index == index), None)
                # Some services give each call the same index, or none, so a name with a new ID starts a call too.
                # Others repeat both in every piece, or make a new ID for each.
                if call is None or (name and id not in ("", call.id)):
                    call = _Call(index)
                    self.calls.append(call)
                call.id = call.id or id
                call.name = call.name or name
                call.arguments += function.get("arguments") or ""
        self.text += text
        return text

    def completion(self) -> Completion:
        if self.finish in (None, "error"):
            raise TransientError("the answer ended before it was complete")
        if self.finish == "content_filter":
            raise MinicombError("the service's content filter stopped the answer")
        calls = tuple(ToolCall(call.id, call.name, _arguments(call.arguments)) for call in self.calls)
        return Completion(self.text, calls, self.usage, cut=self.finish == "length", reasoning=self._reasoning())

    def _reasoning(self) -> Mapping[str, Any] | None:
        """What the model thought, in one of the forms it came in. Only the list is sure to be complete."""
        came: dict[str, Any] = {name: _whole(text) for name, text in self.thoughts.items()}
        if self.details is not None:
            whole = [{n: _whole(v) if isinstance(v, str) else v for n, v in part.items()} for part in self.details]
            came = {"reasoning_details": whole, **came}
        # An empty one is the last choice, but better than none: DeepSeek wants the field back also when it is empty.
        return next(({name: value} for name, value in sorted(came.items(), key=lambda item: not item[1])), None)


def _add_detail(details: list[dict[str, Any]], piece: Mapping[str, Any]) -> None:
    """Add a piece of the reasoning to the part it belongs to, or start a new part."""
    last = details[-1] if details else {}
    # A signature ends its text, and what is encrypted comes whole. Some services give every part the same index.
    ended = last.get("signature") or piece.get("type") == "reasoning.encrypted"
    if ended or not details or any(last.get(name) != piece.get(name) for name in ("type", "index")):
        details.append(dict(piece))
        return
    for name, value in piece.items():
        if name in ("text", "summary"):
            last[name] = (last.get(name) or "") + (value or "")
        elif value is not None:
            last[name] = value


def _whole(text: str) -> str:
    """`text` with the surrogate pairs joined that were split over two pieces."""
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def _arguments(text: str) -> Mapping[str, Any] | str:
    """The object that the model wrote, or its text when that is not one. For a tool without any, some write nothing."""
    text = _whole(text)
    try:
        value = json.loads(text or "{}")
    except ValueError:
        return text
    return value if isinstance(value, dict) else text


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
        "messages": [_message(message) for message in request.messages],
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if request.tools:
        body["tools"] = [
            {
                "type": "function",
                "function": {"name": tool.name, "description": tool.description, "parameters": tool.parameters},
            }
            for tool in request.tools
        ]
    if request.schema is not None:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "reply", "schema": request.schema}}
    return body | dict(request.options)


def _message(message: Message) -> dict[str, Any]:
    sent: dict[str, Any] = {"role": message.role, "content": message.text, **(message.reasoning or {})}
    if message.tool_calls:
        # Some services refuse a text that is empty or blank.
        sent["content"] = message.text if message.text.strip() else None
        sent["tool_calls"] = [
            {"id": call.id, "type": "function", "function": {"name": call.name, "arguments": _written(call.arguments)}}
            for call in message.tool_calls
        ]
    if message.tool_call_id is not None:
        sent["tool_call_id"] = message.tool_call_id
    return sent


def _written(arguments: Mapping[str, Any] | str) -> str:
    """The arguments as a JSON object. Some services refuse a chat with any other, even if their own model wrote it."""
    return json.dumps({"invalid_arguments": arguments} if isinstance(arguments, str) else arguments)
