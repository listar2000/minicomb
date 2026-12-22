"""Agents, LLMs, and the chats with them."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

from minicomb.checks import Checks
from minicomb.workspace import Workspace

type Reading = Mapping[str, Workspace | Path]
"""Folders an agent may read beside its workspace, by name. It finds each at `/reading/<name>`."""


@dataclass(frozen=True)
class Work:
    """How a loop ended when it passed."""

    attempts: int
    """The agent's turns. It is 0 when `check_first` found nothing to do."""
    text: str
    """The agent's last message."""


class Chat:
    """A conversation you drive yourself. The end of the step or check closes it, and so does `async with`."""

    async def say(self, message: str, *, schema: Mapping[str, Any] | None = None) -> Any:
        """Send a message and return the reply's text.

        With `schema`, return the reply as a JSON value that matches it. A reply that does not match goes back with
        its problems, up to three times, and then raises `MinicombError`. An agent finds the schema in its message.

        Raise `MinicombError` for an agent's turn that took longer than `turn_timeout_s`, and for an LLM's reply that
        its output limit cut off. With `schema`, such a reply goes back like one that does not match.
        """
        raise NotImplementedError

    async def close(self) -> None:
        raise NotImplementedError

    async def __aenter__(self) -> Self:
        raise NotImplementedError

    async def __aexit__(self, *error: object) -> None:
        raise NotImplementedError


@dataclass(frozen=True)
class Agent:
    """A model that works in a sandbox. The settings table `agent.<name>` says which model, harness and sandbox."""

    name: str

    async def work(
        self,
        ws: Workspace,
        prompt: str,
        *,
        until: Checks = (),
        makes: str | Sequence[str] = (),
        reading: Reading | None = None,
        attempts: int | None = None,
        patience: int | None = None,
        check_first: bool = False,
    ) -> Work:
        """Have the agent edit `ws` until the checks pass. This is the loop.

        Each attempt is one turn in the same chat, followed by the checks. The problems they find are the next
        message. `makes` are patterns that must match before any check runs, and a missing one is a problem.

        When the last attempt still has problems, `ws` stays as it was and the call raises `Reject`, with the
        problems and the last attempt's files. A turn that takes longer than `turn_timeout_s` is stopped, and the
        checks run on what is there. `patience` ends the loop early after that many attempts in a row
        with the same problems. With `check_first`, the checks run before the first turn, which is skipped if they
        pass and otherwise carries their problems.
        """
        raise NotImplementedError

    def chat(self, ws: Workspace, *, reading: Reading | None = None) -> Chat:
        """Open a conversation. The agent gets `ws` as it is at each message, and after each reply `ws` holds its
        edits."""
        raise NotImplementedError


@dataclass(frozen=True)
class LLM:
    """A model called without a sandbox. The settings table `llm.<name>` says which model and endpoint."""

    name: str

    async def ask(self, message: str, *, schema: Mapping[str, Any] | None = None) -> Any:
        """One message and its reply, as `Chat.say` gives it."""
        raise NotImplementedError

    def chat(self) -> Chat:
        raise NotImplementedError
