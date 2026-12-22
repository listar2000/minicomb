"""The built-in endpoint, for any service with an OpenAI-compatible chat completions API."""

from __future__ import annotations

from collections.abc import Callable

from minicomb.protocols import Completion, CompletionRequest


class OpenAIEndpoint:
    """Sends requests to `<url>/chat/completions` and reads the streamed answer."""

    def __init__(self, url: str, key: str | None = None) -> None:
        raise NotImplementedError

    async def complete(self, request: CompletionRequest, *, on_text: Callable[[str], None] | None = None) -> Completion:
        raise NotImplementedError
