"""The exceptions that decide how an item ends."""

from __future__ import annotations

import difflib
from collections.abc import Collection, Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from minicomb.workspace import Version


class MinicombError(Exception):
    """The base of every error minicomb raises. One that escapes a pipeline makes the item `failed`, unless it is a
    `Reject`."""


class Reject(MinicombError):
    """Give this item up: its content is not good enough. One that escapes a pipeline makes the item `rejected`.

    `problems` are the problems still open, if checks found any. A text is one problem. `version` has the files of the
    last attempt when a loop ran out of attempts, so a pipeline can catch the rejection and keep some of the work. It
    is None when a check gave the item up, or your own code without a `version`. This one keeps the draft:

    ```python
    try:
        await writer.work(ws, "Write draft.md.", writes="draft.md", until=[quality])
    except Reject as rejection:
        last = rejection.version
        if last is None or not await last.exists("draft.md"):
            raise
        await ws.copy("draft.md", of=last)
    ```
    """

    def __init__(self, reason: str, *, problems: Sequence[str] = (), version: Version | None = None) -> None:
        # `str`, because `raise Reject(error)` is an easy slip.
        self.reason = str(reason)
        super().__init__(self.reason)
        self.problems = (problems,) if isinstance(problems, str) else tuple(map(str, problems))
        self.version = version


class FileProblem(Reject):
    """A workspace file is missing or unreadable, a Dockerfile in it does not build, or a sandbox lacks a folder to
    download.

    Inside a check it counts as a problem the check found. In a step it rejects the item, as any `Reject` does.
    """


class TransientError(MinicombError):
    """Something outside the pipeline failed and may work if tried again, such as an overloaded endpoint.

    Plug-ins raise it. Minicomb retries the operation; when no retry remains, the item is `failed`.
    """


class SandboxEnded(TransientError):
    """A sandbox has ended. What failed in it may work in a new one, and asking this one again is of no use."""


class SaveGone(MinicombError):
    """There is no such save of a sandbox any more."""


class SettingsError(MinicombError):
    """The settings, the pipeline reference or the command line is wrong. Raised before any item starts.

    Some mistakes are found later, when an item first uses what they are about: an agent, LLM or sandbox that does not
    exist, a `build` that does not build, and what `docs/settings.md` lists.
    """


class WorkspaceBusy(MinicombError):
    """Two calls that run at the same time may change the same file, or did. Say with `writes` what each of them writes,
    or give each its own fork."""


def told_by(error: BaseException) -> str:
    """What to tell a person about an error: its text, and its kind too if it is not one of minicomb's or has no
    text."""
    text, kind = str(error), type(error).__name__
    if not text:
        return kind
    return text if isinstance(error, MinicombError) else f"{kind}: {text}"


def closest(name: str, known: Iterable[str]) -> str | None:
    """The name that someone probably meant who wrote `name`, or the beginning of one."""
    by_letters = {each.lower(): each for each in known}
    begin = [letters for letters in by_letters if name and letters.startswith(name.lower())]
    close = begin if len(begin) == 1 else difflib.get_close_matches(name.lower(), by_letters, n=1)
    return by_letters[close[0]] if close else None


def misspelling_of(name: str, known: Iterable[str]) -> str | None:
    """The name that `name` differs from by a slip. One that begins like it can be another name on purpose."""
    by_letters = {each.lower(): each for each in known}
    close = difflib.get_close_matches(name.lower(), by_letters, n=1, cutoff=0.75)
    return by_letters[close[0]] if close else None


def nearest(path: Path, others: Iterable[Path]) -> str:
    """The end of an error about a file or folder that is not there: which of the `others` was meant, if any."""
    by_name = {other.name.removesuffix(".py"): other for other in others}  # All have it, so it says nothing.
    meant = closest(path.name.removesuffix(".py"), by_name)
    return f'; did you mean "{by_name[meant]}"?' if meant else ""


def instead(name: str, known: Collection[str]) -> str:
    """The end of an error about a name that is not `known`: which one was meant, or which ones there are."""
    if meant := closest(name, known):
        return f'did you mean "{meant}"?'
    more = f" and {len(known) - 20} more" if len(known) > 20 else ""
    return f"there {'is' if len(known) == 1 else 'are'} {', '.join(list(known)[:20]) or 'none'}{more}"
