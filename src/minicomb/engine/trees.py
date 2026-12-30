"""The files of a commit as plain values: where a name leads, and what comes of a change or a landing.

Both kinds of history use it, so they cannot disagree about a name, a link or a conflict. Nothing here touches a file.
"""

from __future__ import annotations

import hashlib
import heapq
import os
import posixpath
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any

from minicomb.engine.history import CommitId, Committed, File, Names
from minicomb.errors import FileProblem, WorkspaceBusy
from minicomb.patterns import Patterns, covers

type Tree = Mapping[str, File]
"""The files and links of a commit by name. There are no folders in it, because nothing may depend on an empty one."""

_MOST_LINKS = 40
"""How many links a name may lead through, as in Linux."""


def around(name: str) -> Iterator[str]:
    """The folders that a file is in, from the outermost."""
    end = name.find("/")
    while end > 0:
        yield name[:end]
        end = name.find("/", end + 1)


def folders_of(names: Iterable[str]) -> set[str]:
    folders: set[str] = set()
    for name in names:
        folder = name
        while (folder := folder.rpartition("/")[0]) and folder not in folders:
            folders.add(folder)
    return folders


def inside(tree: Tree, folder: str) -> dict[str, File]:
    """What is in a folder, with names relative to it."""
    if folder == ".":
        return dict(tree)
    start = f"{folder}/"
    return {
        name[len(start) :]: _named(name[len(start) :], file)
        for name, file in tree.items()
        if name[: len(start)] == start
    }


def covered(tree: Tree, patterns: Patterns) -> list[File]:
    """What the patterns cover, sorted by name."""
    return [tree[name] for name in sorted(tree) if covers(patterns, name)]


def digest_of(files: Iterable[File]) -> str:
    """A hash of these files, which are sorted by name: of their names, contents, links and modes."""
    hash = hashlib.sha256()
    for file in files:
        kind = b"l" if file.link is not None else b"x" if file.executable else b"f"
        hash.update(b"%s\0%s%s" % (os.fsencode(file.name), kind, file.hash.encode()))
    return hash.hexdigest()


def names_of(names: Collection[str]) -> Names:
    first = heapq.nsmallest(100, names)
    return Names(len(names), tuple(os.fsencode(name).decode(errors="replace") for name in first))


def kinds_of(changed: set[str], before: Tree, after: Tree) -> dict[str, set[str]]:
    """The files that `changed`, by the names that `Committed` has for them."""
    return {"changed": changed, "added": changed - before.keys(), "deleted": changed - after.keys()}


def committed(id: CommitId, kinds: Mapping[str, Collection[str]], *, parent: CommitId | None = None) -> Committed:
    names: dict[str, Any] = {kind: names_of(some) for kind, some in kinds.items()}
    return Committed(id, parent=parent, **names)


def real_name(tree: Tree, name: str, *, folder: str = ".", follow_last: bool = True) -> str:
    """Where a name in `folder` leads when each link on the way is followed, and with `follow_last` one at its end too,
    as seen from the top. Nothing need be there. Raise `FileProblem` when it leads out of `folder`, and when no file can
    have such a name."""
    try:
        os.fsencode(f"{folder}/{name}")
    except UnicodeEncodeError:
        raise FileProblem(f"{name[:300]!r} cannot be the name of a file") from None
    top = [] if folder == "." else folder.split("/")
    waiting, done, links = name.split("/")[::-1], list(top), 0
    if name.startswith("/"):
        raise FileProblem(f"{name} leads out of the folder")
    while waiting:
        part = waiting.pop()
        if part == "..":
            if len(done) == len(top):
                raise FileProblem(f"{name} leads out of the folder")
            done.pop()
        elif part not in ("", "."):
            found = tree.get("/".join([*done, part]))
            if found is None or found.link is None or not (waiting or follow_last):
                done.append(part)
                continue
            links += 1
            if found.link.startswith("/"):
                raise FileProblem(f"{name} leads out of the folder")
            if links > _MOST_LINKS:
                raise _Inside(f"{name} leads through links that never end")
            waiting += found.link.split("/")[::-1]
    if len(done) == len(top):
        raise _Inside(f"{name} is the folder itself")
    if "\0" in name or any(len(os.fsencode(part)) > 255 for part in done) or len(os.fsencode("/".join(done))) > 3000:
        raise FileProblem(f"{name[:300]!r} cannot be the name of a file")
    return "/".join(done)


def file_at(tree: Tree, name: str) -> File:
    """The file that a name leads to. Raise `FileProblem` when there is none."""
    real = real_name(tree, name)
    if real in tree:
        return tree[real]
    start = f"{real}/"
    is_folder = any(other.startswith(start) for other in tree)
    raise FileProblem(f"{name} is not a file" if is_folder else f"{name} is missing")


def pick(tree: Tree, name: str) -> File | dict[str, File]:
    """The file, link or folder with this name. Raise `FileProblem` when there is none."""
    if posixpath.normpath(name) == ".":
        return dict(tree)
    real = real_name(tree, name, follow_last=False)
    found = tree.get(real) or inside(tree, real)
    if not found:
        raise FileProblem(f"{name} is missing")
    return found


def write(tree: dict[str, File], name: str, content: File) -> None:
    """Write this content to `name`. A file that was executable stays so."""
    real = real_name(tree, name)
    _check_free(tree, real, name)
    was = tree.get(real)
    tree[real] = replace(content, name=real, executable=was is not None and was.executable)


def put(tree: dict[str, File], name: str, source: File | Tree) -> None:
    """Make `name` equal to a file, a link or a folder."""
    if posixpath.normpath(name) == ".":
        if isinstance(source, File):
            raise FileProblem("a file cannot take the place of the whole folder")
        source = dict(source)
        tree.clear()
        tree.update(source)
        return
    real = real_name(tree, name, follow_last=False)
    if any(way in tree for way in around(real)):
        raise FileProblem(f"{name} cannot be written, because a part of its path is not a folder")
    for other in [other for other in tree if other == real or other.startswith(f"{real}/")]:
        del tree[other]
    if isinstance(source, File):
        tree[real] = _named(real, source)
    else:
        tree.update({f"{real}/{below}": _named(f"{real}/{below}", file) for below, file in source.items()})


def remove(tree: dict[str, File], patterns: Patterns) -> None:
    for name in [name for name in tree if covers(patterns, name)]:
        del tree[name]


def fetched(tree: Tree, patterns: Patterns, folder: str) -> list[File]:
    """What a local copy of `folder` gets, with names relative to it. A link that leads out of it is left out."""
    top = inside(tree, folder)
    return [file for file in covered(top, patterns) if file.link is None or _stays_inside(top, file.name)]


@dataclass(frozen=True)
class Landing:
    """What comes of a landing."""

    tree: Tree
    kinds: Mapping[str, Collection[str]]
    """For `committed`, with names relative to the folder that landed."""


def land(onto: Tree, base: Tree, end: Tree, only: Patterns, folder: str) -> Landing:
    """What `History.land` says."""
    top = "" if folder == "." else f"{folder}/"
    names = [name for name in base.keys() | end.keys() if name[: len(top)] == top and base.get(name) != end.get(name)]
    landing = {name for name in names if covers(only, name[len(top) :])}
    behind = {name for name in names if name not in landing}
    put_back = {name for name in behind if name in onto and onto[name] != end.get(name)}
    # The file that lands is one that nobody else has changed (C5).
    busy = {name for name in landing if onto.get(name) not in (base.get(name), end.get(name))}
    tree = {name: file for name, file in onto.items() if name not in landing}
    tree |= {name: end[name] for name in landing if name in end}
    if busy:
        raise WorkspaceBusy(f"another call changed this meanwhile: {_listed(busy)}")
    folders = folders_of(tree)
    blocked = {
        name for name in landing if name in end and (name in folders or any(way in tree for way in around(name)))
    }
    if blocked:
        raise WorkspaceBusy(
            f"there is no place for {_listed(blocked)}, because a file is where a folder has to be, or the other way "
            "round; if this call removed what is in the way, its `writes` has to cover that too"
        )
    kinds = kinds_of(landing, base, end) | {"put_back": put_back, "left_out": behind - put_back}
    return Landing(tree, {kind: [name[len(top) :] for name in some] for kind, some in kinds.items()})


def _named(name: str, file: File) -> File:
    return replace(file, name=name)


def _check_free(tree: Tree, real: str, name: str) -> None:
    """Raise `FileProblem` when a file cannot be there, because of a file on the way or a folder in its place."""
    if any(way in tree for way in around(real)):
        raise FileProblem(f"{name} cannot be written, because a part of its path is not a folder")
    if any(other.startswith(f"{real}/") for other in tree):
        raise FileProblem(f"{name} cannot be written, because it is a folder")


class _Inside(FileProblem):
    """A name leads to no file, but not out of the folder either."""


def _stays_inside(tree: Tree, name: str) -> bool:
    try:
        real_name(tree, name)
    except _Inside:
        return True
    except FileProblem:
        return False
    return True


def _listed(names: Collection[str]) -> str:
    first = ", ".join(names_of(names).first[:10])
    return first + (f" and {len(names) - 10} more" if len(names) > 10 else "")
