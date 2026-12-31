"""Which files an item delivers, and under which names, so that each folder that stands alone has all it needs.

That is each folder that a pattern such as `*/` matches, because somebody may pass on just that one. No file is touched
here.
"""

from __future__ import annotations

import posixpath
from bisect import bisect_left
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import replace

from minicomb.engine.files.trees import File, Tree, around, folders_of
from minicomb.errors import MinicombError
from minicomb.patterns import Patterns, covers, excluded, folder_alone

_MOST_ADDED = 200_000
"""How many files links may add to one folder that stands alone. A few folders that link to each other have more paths
than a disk can hold."""

_MOST_LEVELS = 64
"""How many copies of folders may be in each other. In a long chain, each link would become a copy of all the rest."""

_MOST_LINKS = 40
"""How many links a name may lead through, as in Linux."""


def delivery(tree: Tree, patterns: Patterns) -> dict[str, File]:
    """What `patterns` deliver of a workspace with the files `tree`.

    A link stays as it is if it still leads to the same file or folder, without leaving the folder that stands alone.
    Otherwise it is written anew if that comes along elsewhere in this folder, and if not, it becomes a copy of the file
    or, in a folder that stands alone, of the folder. What is not there, or not in the workspace, is left out. Raise
    `MinicombError` when links add too many files."""
    return _Delivery(tree, patterns).files


class _Delivery:
    def __init__(self, tree: Tree, patterns: Patterns) -> None:
        self._tree = _without_dead_links(tree)
        self._folders, self._names = folders_of(self._tree), sorted(self._tree)
        self._patterns = patterns
        self.files = {name: file for name, file in self._tree.items() if covers(patterns, name)}
        self._folders_now = folders_of(self.files)
        self._copies: dict[str, str] = {}
        """What the file or folder of the workspace is that took the place of a link."""
        self._written_anew: set[str] = set()
        self._added = Counter[str]()
        """How many files links have added to each folder that stands alone."""
        # What takes the place of one link can be what another one was broken without, or the other way round.
        while broken := [name for name in self._links(self.files) if self._is_broken(name)]:
            while broken:
                name = broken.pop()
                if name in self.files and self._is_broken(name):
                    broken += self._repair(self._culprit(name))
            self._folders_now = folders_of(self.files)

    def _links(self, names: Iterable[str]) -> list[str]:
        return sorted((name for name in names if self.files[name].link is not None), reverse=True)

    def _origin(self, name: str) -> str:
        """The name in the workspace of what is delivered as `name`."""
        at = next((at for at in reversed([*around(name), name]) if at in self._copies), None)
        return name if at is None else self._copies[at] + name[len(at) :]

    def _is_broken(self, name: str) -> bool:
        end, _ = _follow(self._tree, self._folders, self._origin(name))
        place, _ = _follow(self.files, self._folders_now, name, folder_alone(self._patterns, name))
        return place is None or self._origin(place) != end

    def _culprit(self, name: str) -> str:
        """The last broken link on the way of a broken one. When that is repaired, the others may work as they are."""
        _, way = _follow(self.files, self._folders_now, name, folder_alone(self._patterns, name))
        return next(link for link in reversed(way) if self._is_broken(link))

    def _repair(self, name: str) -> list[str]:
        """Put what it needs in the place of a broken link, or nothing. The new links are the answer."""
        end, _ = _follow(self._tree, self._folders, self._origin(name))
        file, alone = self.files.pop(name), folder_alone(self._patterns, name)
        if not end or name in self._written_anew:  # Never a copy of the whole workspace.
            return []
        inside = [at for at in around(name) if at in self._copies]  # Copies of folders that it is in.
        for at in [*reversed(inside), ""]:
            source = self._copies.get(at, "")
            place = at + end[len(source) :]
            if _is_in(end, source) and _is_in(place, alone) and (place in self._folders_now or place in self.files):
                self._written_anew.add(name)
                self.files[name] = replace(file, link=posixpath.relpath(place, posixpath.dirname(name) or "."))
                return []
        if end in self._tree:
            self._copies[name], self.files[name] = end, self._tree[end]
        elif alone:
            self._copies[name] = end
            return self._copy(end, name, alone, len(inside) + 1)
        return []

    def _copy(self, folder: str, to: str, alone: str, level: int) -> list[str]:
        first, end = (bisect_left(self._names, folder + sign) for sign in "/0")  # `0` comes right after `/`.
        new = {
            to + name[len(folder) :]: self._tree[name]
            for name in self._names[first:end]
            # A link right to what a pattern leaves out does bring it.
            if not excluded(self._patterns, name, but_for=folder)
            and not excluded(self._patterns, to + name[len(folder) :])
        }
        self._added[alone] += len(new)
        for most, count, what in (
            (_MOST_ADDED, self._added[alone], "files"),
            (_MOST_LEVELS, level, "copies of folders in each other"),
        ):
            if count > most:
                raise MinicombError(
                    f"links add more than {most:,} {what} to {alone}; one of them is {to}, which leads to {folder}. "
                    "Let the pipeline link to smaller folders, or to fewer, before you go on"
                )
        self.files |= new
        self._folders_now |= folders_of(new)
        return self._links(new)


def _without_dead_links(tree: Tree) -> Tree:
    """A folder goes with the last link in it, and then other links to this folder are dead too."""
    links = [name for name, file in tree.items() if file.link is not None]
    while True:
        folders = folders_of(tree)
        dead = {name for name in links if _follow(tree, folders, name)[0] is None}
        if not dead:
            return tree
        tree = {name: file for name, file in tree.items() if name not in dead}
        links = [name for name in links if name not in dead]


def _is_in(name: str, folder: str) -> bool:
    return not folder or f"{name}/".startswith(f"{folder}/")


def _follow(files: Tree, folders: Collection[str], name: str, top: str = "") -> tuple[str | None, list[str]]:
    """Where a link leads as a computer follows it, and all links on this way. It is None if nothing is there, or if the
    way leaves the folder `top`."""
    way: list[str] = []
    start = top.split("/") if top else []
    done, waiting = [*start], name.split("/")[len(start) :][::-1]
    while waiting:
        part = waiting.pop()
        if part == "..":
            if len(done) == len(start):
                return None, way
            done.pop()
        elif part not in ("", "."):
            path = "/".join([*done, part])
            if (file := files.get(path)) and file.link is not None:
                way.append(path)
                if file.link.startswith("/") or len(way) > _MOST_LINKS:
                    return None, way
                waiting += file.link.split("/")[::-1]
            elif path in folders or (file and not waiting):
                done.append(part)
            else:
                return None, way
    return "/".join(done), way
