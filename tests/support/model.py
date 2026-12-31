"""The rules of contributing/history.md on dictionaries: a commit is the name of each file and link, and what it is.

It is written from the rules alone, and slowly on purpose. The tests do everything twice, in a real history and here,
and compare. So it shares no code with `src/minicomb`, and has patterns of its own.
"""

from __future__ import annotations

import posixpath
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

type Patterns = tuple[str, ...] | None


@dataclass(frozen=True)
class File:
    content: bytes
    executable: bool = False


@dataclass(frozen=True)
class Link:
    to: str


@dataclass(frozen=True)
class Pipe:
    """Or a socket, or a device. A view may have one, and a commit never does."""


type Tree = dict[str, File | Link | Pipe]
"""Files by name. A name that is no UTF-8 is as `os.fsdecode` gives it. There are no folders, because of W6."""


class Refused(Exception):
    """The operation must raise `FileProblem`."""


class Endless(Refused):
    """It leads nowhere, or to the whole folder, but not out."""


class Busy(Exception):
    """The operation must raise `WorkspaceBusy`."""


# Patterns


def covers(patterns: Patterns, name: str) -> bool:
    if patterns is None:
        return True  # P4
    adding = [pattern for pattern in patterns if not pattern.startswith("!")]
    leaving_out = [pattern[1:] for pattern in patterns if pattern.startswith("!")]
    if leaving_out and not adding:
        adding = ["**"]  # P3
    return any(_covers(each, name) for each in adding) and not any(_covers(each, name) for each in leaving_out)


def _covers(pattern: str, name: str) -> bool:
    if "*" in pattern and not pattern.endswith("/"):
        return _fits(pattern, name)  # P2
    itself = [] if "*" in pattern else [name]  # P2 with `/` at its end covers no file of that name, and P1 does.
    return any(_fits(pattern.rstrip("/"), each) for each in [*itself, *around(name)])


def _fits(pattern: str, text: str, begins: bool = True) -> bool:
    """Whether the whole text matches. `begins` says whether a part of the path begins here."""
    if pattern.startswith("**"):
        if begins and pattern.startswith("**/") and _fits(pattern[3:], text):
            return True  # No folder at all.
        return _fits(pattern[2:], text, False) or (text != "" and _fits(pattern, text[1:], False))
    if pattern.startswith("*"):
        return _fits(pattern[1:], text, False) or (text[:1] not in ("", "/") and _fits(pattern, text[1:], False))
    if not pattern or not text:
        return pattern == text
    return pattern[0] == text[0] and _fits(pattern[1:], text[1:], pattern[0] == "/")


# Names and trees


def around(name: str) -> list[str]:
    """The folders that a file is in."""
    parts = name.split("/")
    return ["/".join(parts[:count]) for count in range(1, len(parts))]


def clashes(name: str, others: Iterable[str]) -> bool:
    """Whether one is a file where the other needs a folder."""
    return any(other in around(name) or name in around(other) for other in others)


def inside(tree: Tree, folder: str) -> Tree:
    """What is in a folder, with names relative to it."""
    if folder == ".":
        return dict(tree)
    return {name[len(folder) + 1 :]: what for name, what in tree.items() if folder in around(name)}


def put(tree: Tree, folder: str, content: Tree) -> Tree:
    """`tree` with this and nothing else in `folder`."""
    if folder == ".":
        return dict(content)
    rest = {name: what for name, what in tree.items() if folder not in around(name)}
    return rest | {f"{folder}/{name}": what for name, what in content.items()}


def differences(one: Tree, other: Tree) -> set[str]:
    return {name for name in one.keys() | other.keys() if one.get(name) != other.get(name)}


# Views


@dataclass(frozen=True)
class Reply:
    """What has to become of a reply, or of a line that lands."""

    commit: Tree
    changed: set[str]
    added: set[str]
    deleted: set[str]
    put_back: set[str]
    left_out: set[str]


@dataclass
class View:
    """What a view has to show, and what becomes of its replies."""

    at: Tree
    """The commit that it shows."""
    sees: Patterns = None
    writes: Patterns = ()
    evidence: Sequence[Patterns] = ()
    folder: str = "."
    clean: Callable[[Tree], Tree] = dict
    """Leaves only what a commit can have (W9)."""
    beside: Tree = field(default_factory=dict)
    """What earlier replies left that is in no commit."""

    def shown(self) -> Tree:
        return self._of(self.at) | self.beside

    def end_reply(self, left: Tree) -> Reply:
        """`left` is what the reply left in `/workspace`."""
        before, showed = inside(self.at, self.folder), self._of(self.at)
        outside = {name: what for name, what in before.items() if not covers(self.writes, name)}
        put_back = {name for name in outside if name in showed and left.get(name) != showed[name]}  # W2
        # W1. What cannot be there together with something outside gives way (W4).
        kept = {name: what for name, what in left.items() if covers(self.writes, name) and not clashes(name, outside)}
        kept = self.clean({name: what for name, what in kept.items() if not isinstance(what, Pipe)})
        ours = kept.keys() | (outside.keys() & showed.keys())
        left_out = {name: what for name, what in left.items() if name not in ours}  # W3, W4, W5 and W9
        after = outside | kept
        self.at = put(self.at, self.folder, after)
        self._keep_beside(left_out)
        changed = differences(before, after)
        return Reply(self.at, changed, changed - before.keys(), changed - after.keys(), put_back, set(left_out))

    def end_quiet_reply(self) -> Reply:
        """No command ran, so nothing changed."""
        return Reply(self.at, set(), set(), set(), set(), set(self.beside))

    def move(self, to: Tree) -> None:
        self.at = to
        self._keep_beside(self.beside)

    def _of(self, commit: Tree) -> Tree:
        """S1, S3 and S8."""
        patterns = (self.sees, self.writes, *self.evidence)
        return {n: what for n, what in inside(commit, self.folder).items() if any(covers(each, n) for each in patterns)}

    def _keep_beside(self, files: Tree) -> None:
        """W3, and W8: where the commit shows something, that counts."""
        shown = self._of(self.at)
        self.beside = {n: what for n, what in files.items() if n not in shown and not clashes(n, shown)}


# Commits


def land(onto: Tree, base: Tree, end: Tree, only: Patterns = None, folder: str = ".") -> Reply:
    ours, theirs = inside(end, folder), inside(onto, folder)
    different = differences(inside(base, folder), ours)
    changed = {name for name in different if covers(only, name)}
    put_back = {name for name in different - changed if name in theirs and theirs[name] != ours.get(name)}
    landing = {name if folder == "." else f"{folder}/{name}" for name in changed}
    if any(onto.get(name) not in (base.get(name), end.get(name)) for name in landing):
        raise Busy  # C5
    landed = {name: what for name, what in onto.items() if name not in landing}  # C4
    landed |= {name: end[name] for name in landing if name in end}
    if any(clashes(name, landed) for name in landing if name in end):
        raise Busy  # C5
    added, deleted = changed - inside(base, folder).keys(), changed - ours.keys()
    return Reply(landed, changed, added, deleted, put_back, different - changed - put_back)


def write(tree: Tree, name: str, content: bytes) -> Tree:
    name = real_name(tree, name)
    if clashes(name, tree):
        raise Refused
    before = tree.get(name)
    return tree | {name: File(content, isinstance(before, File) and before.executable)}


def replace(tree: Tree, name: str, source: Tree | File | Link) -> Tree:
    """`tree` with `name` made equal to a folder, a file or a link."""
    if posixpath.normpath(name) == ".":
        if not isinstance(source, dict):
            raise Refused
        return dict(source)
    name = real_name(tree, name, follow_last=False)
    rest = {each: what for each, what in tree.items() if each != name and name not in around(each)}
    if any(folder in rest for folder in around(name)):
        raise Refused
    return put(rest, name, source) if isinstance(source, dict) else rest | {name: source}


def pick(tree: Tree, name: str) -> Tree | File | Link:
    """The folder, file or link of this name."""
    if posixpath.normpath(name) == ".":
        return dict(tree)
    name = real_name(tree, name, follow_last=False)
    found = tree.get(name) or inside(tree, name)
    if not found:
        raise Refused
    return found


def remove(tree: Tree, patterns: Patterns) -> Tree:
    return {name: what for name, what in tree.items() if not covers(patterns, name)}


def read(tree: Tree, name: str) -> bytes:
    found = tree.get(real_name(tree, name))
    if not isinstance(found, File):
        raise Refused
    return found.content


def fetch(tree: Tree, patterns: Patterns, folder: str = ".") -> Tree:
    top = inside(tree, folder)
    return {name: what for name, what in top.items() if covers(patterns, name) and not leads_out(top, name)}


def leads_out(tree: Tree, name: str) -> bool:
    try:
        real_name(tree, name)
    except Endless:
        return False
    except Refused:
        return True
    return False


def real_name(tree: Tree, name: str, follow_last: bool = True) -> str:
    """Where a name leads when every link on the way is followed. Refused when that is outside."""
    waiting, done, followed = name.split("/")[::-1], [], 0
    if name.startswith("/"):
        raise Refused
    while waiting:
        part = waiting.pop()
        if part == "..":
            if not done:
                raise Refused
            done.pop()
        elif part not in ("", "."):
            found = tree.get("/".join([*done, part]))
            if isinstance(found, Link) and (waiting or follow_last):
                followed += 1
                if followed > 40:
                    raise Endless
                if found.to.startswith("/"):
                    raise Refused
                waiting += found.to.split("/")[::-1]
            else:
                done.append(part)
    if not done:
        raise Endless
    return "/".join(done)


def without(key: bytes, tree: Tree) -> Tree:
    """W9: the files whose names have no key, with `[secret]` in place of each key in them."""

    def clean(text: str) -> str:
        return as_text(as_bytes(text).replace(key, b"[secret]"))

    cleaned: Tree = {}
    for name, what in tree.items():
        if isinstance(what, File):
            what = File(what.content.replace(key, b"[secret]"), what.executable)
        elif isinstance(what, Link):
            what = Link(clean(what.to))
        if key not in as_bytes(name):
            cleaned[name] = what
    return cleaned


def as_bytes(name: str) -> bytes:
    return name.encode(errors="surrogateescape")


def as_text(name: bytes) -> str:
    return name.decode(errors="surrogateescape")
