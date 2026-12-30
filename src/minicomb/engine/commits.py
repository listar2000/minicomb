"""What this computer knows of an item's commits: those that are not made yet, their files, and contents that were read.

A commit never changes, so nothing here has to be asked for again.
"""

from __future__ import annotations

import asyncio
import posixpath
import shutil
from collections import OrderedDict, defaultdict
from collections.abc import Collection, Sequence

from minicomb.engine import trees
from minicomb.engine.history import Change, CommitId, Copy, File, History, Remove, new_id
from minicomb.engine.trees import Tree
from minicomb.engine.waiting import in_thread
from minicomb.folders import new_folder
from minicomb.patterns import Patterns, covers

_MOST_KEPT = 8_000_000
"""How many bytes of files that were read or written an item keeps, so that they need not be brought again."""

_MOST_LISTED = 50_000
"""Of how many files an item keeps what is known about them, in all its commits together."""

_SMALL = 64_000
"""How large a file may be that is brought along when another one of its folder is read, in bytes."""

_MOST_NEIGHBOURS = 200


class Commit:
    """A commit that is there, or one that will be made when somebody needs it."""

    def __init__(self, id: CommitId, needs: Sequence[Commit] = (), *, is_open: bool = False) -> None:
        self.id = id
        self.needs = [*needs]
        """Which commits it is made from, the one that it changes first. Empty once it is there."""
        self.changes: list[Change] = []
        self.tree: Tree | None = None
        """Its files, if they are known and it is not made yet."""
        self.size = 0
        """How many bytes its changes hold."""
        self.is_open = is_open
        """Whether more changes may be collected in it, because nobody has seen it yet."""
        self.lock = asyncio.Lock()


class _Kept[T]:
    """The things used last, by a name, as many as fit."""

    def __init__(self, most: int) -> None:
        self._most = most
        self._size = 0
        self._things: OrderedDict[str, tuple[T, int]] = OrderedDict()

    def get(self, name: str) -> T | None:
        if name not in self._things:
            return None
        self._things.move_to_end(name)
        return self._things[name][0]

    def keep(self, name: str, thing: T, size: int) -> None:
        if name not in self._things:
            self._things[name] = thing, size
            self._size += size
        while self._size > self._most and len(self._things) > 1:
            self._size -= self._things.popitem(last=False)[1][1]


class Commits:
    """The history of an item, and what is known of it on this computer."""

    def __init__(self, history: History) -> None:
        self.history = history
        self._trees = _Kept[Tree](_MOST_LISTED)
        self._contents = _Kept[bytes](_MOST_KEPT)
        """By their hash."""
        self._folders: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        """The folders of which a small file was read."""

    async def make(self, commit: Commit) -> CommitId:
        """See to it that a commit is there."""
        commit.is_open = False
        waiting = [commit]
        while waiting:
            last = waiting[-1]
            if planned := next((need for need in last.needs if need.needs), None):
                waiting.append(planned)
                continue
            async with last.lock:
                if last.needs:
                    await self.history.change(last.needs[0].id, tuple(last.changes), last.id)
                    if last.tree is not None:
                        self._trees.keep(last.id, last.tree, len(last.tree))
                    last.needs, last.changes, last.tree = [], [], None
            waiting.pop()
        return commit.id

    async def tree(self, commit: Commit) -> Tree:
        if (known := self._known_tree(commit)) is not None:
            return known
        await self.make(commit)
        async with commit.lock:
            if (known := self._known_tree(commit)) is not None:
                return known
            tree = {file.name: file for file in await self.history.files(commit.id)}
            self._trees.keep(commit.id, tree, len(tree))
        return tree

    def _known_tree(self, commit: Commit) -> Tree | None:
        return self._trees.get(commit.id) if commit.tree is None else commit.tree

    async def content(self, commit: Commit, file: File) -> bytes:
        """The content of a file that this commit has. The first small file of a folder is read alone, and with the next
        one come others from there, so a loop over many of them does not make a journey for each."""
        if (known := self._contents.get(file.hash)) is not None:
            return known
        # An older one that has the same may be there already.
        while commit.needs and (tree := self._known_tree(commit.needs[0])) and tree.get(file.name) == file:
            commit = commit.needs[0]
        await self.make(commit)
        folder = posixpath.dirname(file.name)
        if file.size > _SMALL:
            return await self.history.read(commit.id, file.name)
        is_first = folder not in self._folders
        async with self._folders[folder]:
            if not is_first and self._contents.get(file.hash) is None:
                await self._bring_neighbours(commit, file)
            if (known := self._contents.get(file.hash)) is None:
                known = await self.history.read(commit.id, file.name)
                self.keep(file.hash, known)
        return known

    def keep(self, hash: str, content: bytes) -> None:
        if len(content) <= _MOST_KEPT // 4:
            self._contents.keep(hash, content, len(content))

    async def _bring_neighbours(self, commit: Commit, file: File) -> None:
        folder = posixpath.dirname(file.name)
        near = [
            other
            for name, other in (await self.tree(commit)).items()
            if posixpath.dirname(name) == folder and other.link is None and other.size <= _SMALL
            if _is_plain(name) and self._contents.get(other.hash) is None
        ]
        near.sort(key=lambda other: (other.name < file.name, other.name))  # A loop goes on from here.
        del near[_MOST_NEIGHBOURS:]
        while sum(other.size for other in near) > _MOST_KEPT // 4:
            del near[len(near) // 2 :]
        if len(near) < 2:
            return
        to = new_folder()
        await self.history.fetch(commit.id, tuple(other.name for other in near), to)

        def read() -> dict[str, bytes]:
            found = {other.hash: (to / other.name).read_bytes() for other in near if (to / other.name).is_file()}
            shutil.rmtree(to)
            return found

        for hash, content in (await in_thread(read)).items():
            self.keep(hash, content)

    async def only(self, commit: Commit, *shown: Patterns) -> Commit:
        """A commit that has only what one of these lists covers of this one (A4)."""
        tree = await self.tree(commit)
        kept = {name: file for name, file in tree.items() if any(covers(some, name) for some in shown)}
        if len(kept) == len(tree):
            return commit
        result = Commit(new_id(), [commit])
        gone = _as_few(tree.keys() - kept.keys(), kept)
        if len(gone) <= 200 and all(map(_is_plain, gone)):
            result.changes = [Remove(tuple(gone))]
        else:
            result.changes = [
                Remove(None),
                *(Copy(name, name, commit.id) for name in _as_few(kept, tree.keys() - kept)),
            ]
        result.tree = kept
        return result


def _is_plain(name: str) -> bool:
    """Whether this name is a pattern that covers nothing else."""
    return "*" not in name and not name.startswith("!")


def _as_few(names: Collection[str], others: Collection[str]) -> list[str]:
    """The files and folders that together are exactly `names`, where `others` are all the rest."""
    mixed = trees.folders_of(others)
    return sorted({next((way for way in trees.around(name) if way not in mixed), name) for name in names})
