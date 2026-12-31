"""Which files a call sees and writes, as patterns. contributing/history.md has the rules for them, from P1 to P6.

It also runs on the machine that holds the files. So it imports nothing of minicomb, and works with Python 3.9.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Iterable, Sequence
from typing import Optional

Patterns = Optional[tuple[str, ...]]  # noqa: UP045 (an older Python has no other way to write it)
"""None covers everything, and an empty tuple nothing."""

_ANY = "**"
"""A token that stands for any text."""

_PART = "*"
"""A token that stands for any text within one part of a path."""


def checked(patterns: str | Sequence[str] | None) -> Patterns:
    """The patterns as minicomb keeps them. Raise `ValueError` for one that leads out of the folder or names nothing."""
    if patterns is None:
        return None
    return tuple(_checked(pattern) for pattern in ([patterns] if isinstance(patterns, str) else patterns))


def below(folder: str, patterns: Patterns) -> Patterns:
    """The same patterns for whoever stands outside `folder`, which is a plain name or `.`."""
    if folder == ".":
        return patterns
    if patterns is None:
        return (f"{folder}/",)
    # Patterns that only leave something out add everything first, and here that is what is in the folder.
    adding = (f"{folder}/",) if patterns and all(pattern.startswith("!") for pattern in patterns) else ()
    return (*adding, *(f"!{folder}/{p[1:]}" if p.startswith("!") else f"{folder}/{p}" for p in patterns))


def covers(patterns: Patterns, name: str) -> bool:
    if patterns is None:
        return True
    wanted, refused = _compiled(patterns)
    return bool(wanted.fullmatch(name)) and not refused.fullmatch(name)


def leads_to(patterns: Patterns, folder: str) -> bool:
    """Whether something in `folder`, or the folder itself, could be covered. If not, nobody has to look into it."""
    if patterns is None:
        return True
    inside = [tuple(folder), (*folder, "/", _ANY)]
    return any(_meet(way, other) for pattern in _positive(patterns) for way in _ways(pattern) for other in inside)


def names_in(patterns: Patterns) -> tuple[str, ...]:
    """The plain names among the patterns, which have to exist where a rule says so."""
    return tuple(pattern.rstrip("/") for pattern in _positive(patterns or ()) if "*" not in pattern)


def folder_alone(patterns: Patterns, name: str) -> str:
    """The innermost folder around `name` that a pattern such as `*/` or `tasks/*/` matches. Each of these folders
    stands alone. Empty if there is none."""
    each = tuple(p.rstrip("/") for p in _positive(patterns) if "*" in p and p.endswith("/"))
    while each and (name := name.rpartition("/")[0]):
        if covers(each, name):
            return name
    return ""


def excluded(patterns: Patterns, name: str, *, but_for: str = "") -> bool:
    """Whether a pattern with `!` leaves this file out, without those that leave out the whole folder `but_for`."""

    def leaves_out(pattern: str, name: str) -> bool:
        return bool(_compiled((pattern,))[1].fullmatch(name))

    def is_for_all_of(pattern: str, folder: str) -> bool:
        return ("*" not in pattern or pattern.endswith(("/", _ANY))) and leaves_out(pattern, f"{folder}/")

    refusing = [pattern for pattern in patterns or () if pattern.startswith("!")]
    return any(leaves_out(some, name) and not (but_for and is_for_all_of(some, but_for)) for some in refusing)


def overlap(one: Patterns, other: Patterns) -> bool:
    """Whether there could be a file that both cover."""
    if one == () or other == ():
        return False
    return any(
        _meet(way, another)
        for pattern in _without(_positive(one), other)
        for second in _without(_positive(other), one)
        for way in _ways(pattern)
        for another in _ways(second)
    )


def within(inner: Patterns, outer: Patterns) -> str | None:
    """The first pattern in `inner` that goes beyond `outer`, or None if none does."""
    if outer is None:
        return None
    if inner is None:
        return _ANY
    kept_out = [pattern[1:] for pattern in outer if pattern.startswith("!")]
    for pattern in _positive(inner):
        # Someone who names a file that a pattern covers does not mean a folder of that name.
        is_named = "*" not in pattern and covers(outer, pattern.rstrip("/"))
        if not is_named and not any(_is_within(pattern, limit) for limit in _positive(outer)):
            return pattern
        left_out = {pattern[1:] for pattern in inner if pattern.startswith("!")}
        if any(limit not in left_out and overlap((pattern,), (limit,)) for limit in kept_out):
            return pattern
    return None


def _checked(pattern: str) -> str:
    sign = "!" if pattern.startswith("!") else ""
    name = pattern[len(sign) :]
    parts = [part for part in name.split("/") if part not in ("", ".")]
    if name.startswith("/") or ".." in parts or "\0" in name:
        raise ValueError(f"{pattern!r} leads out of the folder; a pattern is relative to it")
    if not parts:
        raise ValueError(f"{pattern!r} names no file; leave it out to mean all files")
    return sign + "/".join(parts) + ("/" if name.endswith("/") else "")


def _positive(patterns: Patterns) -> tuple[str, ...]:
    """The patterns that add something. If all of them leave something out, they add everything first."""
    if patterns is None:
        return (_ANY,)
    adding = tuple(pattern for pattern in patterns if not pattern.startswith("!"))
    return adding or ((_ANY,) if patterns else ())


def _without(patterns: Iterable[str], others: Patterns) -> list[str]:
    """Those that `others` do not leave out as a whole."""
    left_out = [pattern[1:] for pattern in others or () if pattern.startswith("!")]
    return [pattern for pattern in patterns if not any(_is_within(pattern, limit) for limit in left_out)]


def _is_within(pattern: str, limit: str) -> bool:
    if limit == _ANY or pattern == limit:
        return True
    if "*" in limit:  # Only one that goes on for ever covers what may be in a folder of that name.
        if limit.startswith("!"):  # Here it belongs to a name, and `covers` would leave out what follows.
            return False
        return "*" not in pattern and limit.endswith(("/", _ANY)) and covers((limit,), pattern.rstrip("/"))
    return f"{pattern.rstrip('/')}/".startswith(f"{limit.rstrip('/')}/")


@functools.lru_cache(1000)
def _compiled(patterns: tuple[str, ...]) -> tuple[re.Pattern[str], re.Pattern[str]]:
    left_out = [pattern[1:] for pattern in patterns if pattern.startswith("!")]
    return _expression(_positive(patterns)), _expression(left_out)


def _expression(patterns: Iterable[str]) -> re.Pattern[str]:
    meanings = {_ANY: ".*", _PART: "[^/]*"}
    ways = (way for pattern in patterns for way in _ways(pattern))
    # `(?!)` matches nothing, not even an empty name.
    return re.compile("|".join("".join(meanings.get(t) or re.escape(t) for t in way) for way in ways) or "(?!)", re.S)


@functools.lru_cache(1000)
def _ways(pattern: str) -> tuple[tuple[str, ...], ...]:
    """The pattern as lists of characters and of the two tokens. There are several where a part may be missing."""
    ways: list[tuple[str, ...]] = [()]
    for piece in re.split(r"((?<![^/])\*\*/|\*\*|\*)", pattern.rstrip("/")):
        if piece == "**/":  # Any folders, or none.
            ways += [(*way, _ANY, "/") for way in ways]
        else:
            ways = [(*way, *([piece] if piece in (_ANY, _PART) else piece)) for way in ways]
    below = [(*way, "/", _ANY) for way in ways]
    if "*" not in pattern:  # A name stands for a file, or for a folder and all that is in it.
        return (*ways, *below)
    return tuple(below if pattern.endswith("/") else ways)


def _meet(one: Sequence[str], other: Sequence[str]) -> bool:
    """Whether some text fits both."""
    seen, todo = set(), [(0, 0)]
    while todo:
        i, j = todo.pop()
        if (i, j) in seen:
            continue
        seen.add((i, j))
        if i == len(one) or j == len(other):
            if all(token in (_ANY, _PART) for token in (*one[i:], *other[j:])):
                return True
            continue
        a, b = one[i], other[j]
        if a not in (_ANY, _PART) and b not in (_ANY, _PART):
            if a == b:
                todo.append((i + 1, j + 1))
            continue
        # A token stands for nothing, or takes in what the other side has next.
        if a in (_ANY, _PART):
            todo.append((i + 1, j))
        if b in (_ANY, _PART):
            todo.append((i, j + 1))
        if a == _ANY or (a == _PART and b != "/"):
            todo.append((i, j + 1))
        if b == _ANY or (b == _PART and a != "/"):
            todo.append((i + 1, j))
    return False
