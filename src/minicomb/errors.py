"""The exceptions that decide how an item ends."""

from __future__ import annotations

import difflib
from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from minicomb.workspace import Workspace


class MinicombError(Exception):
    """The base of every error minicomb raises. One that escapes a pipeline makes the item `failed`."""


class Reject(MinicombError):
    """Give this item up: its content is not good enough. One that escapes a pipeline makes the item `rejected`.

    `problems` are the problems still open, if checks found any. `workspace` holds the last attempt's files when
    a loop ran out of attempts, so a pipeline can catch the rejection and keep some of the work.
    """

    def __init__(self, reason: str, *, problems: Sequence[str] = (), workspace: Workspace | None = None) -> None:
        # `str`, because `raise Reject(error)` is an easy slip.
        self.reason = str(reason)
        super().__init__(self.reason)
        self.problems = tuple(map(str, problems))
        self.workspace = workspace


class FileProblem(Reject):
    """A workspace file is missing or unreadable, a Dockerfile in it does not build, or a sandbox lacks a folder to
    download.

    Inside a check it counts as a problem the check found.
    """


class TransientError(MinicombError):
    """Something outside the pipeline failed and may work if tried again, such as an overloaded endpoint.

    Plug-ins raise it. Minicomb retries the operation; when no retry remains, the item is `failed`.
    """


class SettingsError(MinicombError):
    """The settings, the pipeline reference or the command line is wrong. Raised before any item starts.

    Two mistakes are found later, when an item first uses what they are about: an agent, LLM, harness or sandbox that
    does not exist, and a `build` that does not build.
    """


class WorkspaceBusy(MinicombError):
    """Two calls tried to change one workspace, or a folder in it, at the same time. Give each its own fork."""


def closest(name: str, known: Collection[str]) -> str | None:
    """The name that someone probably meant who wrote `name`."""
    by_letters = {each.lower(): each for each in known}
    return next((by_letters[close] for close in difflib.get_close_matches(name.lower(), by_letters, n=1)), None)


def instead(name: str, known: Collection[str]) -> str:
    """The end of an error about a name that is not `known`: which one was meant, or which ones there are."""
    if meant := closest(name, known):
        return f'did you mean "{meant}"?'
    more = f" and {len(known) - 20} more" if len(known) > 20 else ""
    return f"there {'is' if len(known) == 1 else 'are'} {', '.join(list(known)[:20]) or 'none'}{more}"
