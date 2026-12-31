"""The workspace: an item's folder, as a pipeline's code sees it. Its files may be anywhere, so calls are awaited."""

from __future__ import annotations

import asyncio
import concurrent.futures
import functools
import json
import os
import posixpath
import shutil
import sys
from collections.abc import Callable, Coroutine, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn, Protocol

from minicomb.errors import FileProblem, MinicombError, Reject
from minicomb.folders import content_of, files_and_links, find, new_folder, remove_links_out
from minicomb.patterns import Patterns, checked, covers
from minicomb.protocols import ExecResult

# Awaiting


class NotAwaited[T](Coroutine[Any, Any, T]):
    """What a method of a workspace returns: a call that begins when it is awaited. Until then it is no value, so
    whatever takes it for one raises `TypeError`."""

    def __init__(self, told: str, begin: Callable[[], Coroutine[Any, Any, T]]) -> None:
        self.told = told
        self._begin = begin
        self._begun: Coroutine[Any, Any, T] | None = None
        self._calls = _calls.get()
        if self._calls is not None:
            self._calls[id(self)] = self

    def _coroutine(self) -> Coroutine[Any, Any, T]:
        if self._begun is None:
            self._begun = self._begin()
            if self._calls is not None:
                del self._calls[id(self)]
        return self._begun

    def __await__(self) -> Any:
        return self._coroutine().__await__()

    def send(self, value: Any) -> Any:
        return self._coroutine().send(value)

    def throw(self, *error: Any) -> Any:
        return self._coroutine().throw(*error)

    def close(self) -> None:
        self._coroutine().close()

    def __repr__(self) -> str:
        return f"<{self.told}, not awaited>"

    def _refuse(self, *_: object) -> NoReturn:
        raise TypeError(f"`await` is missing before {self.told}")

    def __getattr__(self, name: str) -> NoReturn:
        raise AttributeError(f"`await` is missing before {self.told}")

    def __bool__(self) -> bool:
        return self._begun is not None or self._refuse()  # asyncio asks this of the call that a task runs.

    __hash__ = object.__hash__
    __str__ = __format__ = __len__ = __iter__ = __contains__ = __getitem__ = _refuse
    __eq__ = __ne__ = __lt__ = __le__ = __gt__ = __ge__ = __add__ = __radd__ = _refuse


def awaited[**P, T](method: Callable[P, Coroutine[Any, Any, T]]) -> Callable[P, NotAwaited[T]]:
    """Make an async function return a `NotAwaited`."""

    @functools.wraps(method)
    def call(*args: P.args, **kwargs: P.kwargs) -> NotAwaited[T]:
        caller = sys._getframe(1)
        about = repr(args[1])[:60] if len(args) > 1 and isinstance(args[1], str) else ""
        place = f"{Path(caller.f_code.co_filename).name}:{caller.f_lineno}"
        name = call.__name__ if call.__name__ != "__call__" else getattr(args[0], "name", "")
        return NotAwaited(f"{name}({about}) at {place}", lambda: method(*args, **kwargs))

    return call


_calls: ContextVar[dict[int, NotAwaited[Any]] | None] = ContextVar("minicomb_calls", default=None)
"""The calls that were made and not awaited yet, while `all_awaited` looks."""


@contextmanager
def all_awaited() -> Iterator[None]:
    """Raise `MinicombError` at the end of this block when a call on a workspace that was made in it was never awaited.
    It takes the place of a `Reject`, such as for a file that is missing because nobody awaited the call that writes it.
    """
    calls: dict[int, NotAwaited[Any]] = {}
    token = _calls.set(calls)
    rejection = None
    try:
        yield
    except Reject as error:
        rejection = error
    finally:
        _calls.reset(token)
    if calls:
        told = ", ".join(call.told for call in [*calls.values()][:5])
        raise MinicombError(f"`await` is missing, so this never happened: {told}") from rejection
    if rejection:
        raise rejection


# Where the files are


@dataclass(frozen=True)
class Ran(ExecResult):
    """How a command of `Workspace.run` ended, and what became of the files. Each list has at most 100 names."""

    changed: tuple[str, ...] = ()
    """What `writes` covers and the command changed, added or removed. This is in the workspace now."""
    put_back: tuple[str, ...] = ()
    """What `writes` does not cover, and the command changed or removed. The workspace has it as it was."""
    left_out: tuple[str, ...] = ()
    """What `writes` does not cover, and the command added. The workspace does not get it."""


class Files(Protocol):
    """Where a `Version` has its files. In each method, `folder` is that of the version, and names and patterns are
    relative to it. A name that leads out of it raises `FileProblem`. A pattern follows no link."""

    async def names(self, folder: str, patterns: Patterns) -> Sequence[str]:
        """The files and links that the patterns cover, sorted."""
        ...

    async def hashes(self, folder: str, patterns: Patterns) -> Mapping[str, str]:
        """The same with a hash of each: the SHA-256 of its content, or for a link, of where it leads."""
        ...

    async def read(self, folder: str, name: str) -> bytes: ...

    async def fetch(self, folder: str, patterns: Patterns) -> Path: ...

    def fork(self) -> Line: ...


class Line(Files, Protocol):
    """Where a `Workspace` has its files, and what changes them. contributing/history.md has the rules."""

    def version(self) -> Files:
        """The files as they are now."""
        ...

    async def write(self, folder: str, name: str, content: str | bytes) -> None: ...

    async def copy(self, folder: str, source: str, to: str, *, of: Files, of_folder: str) -> None: ...

    async def bring(self, folder: str, source: Path, to: str) -> None: ...

    async def remove(self, folder: str, patterns: Patterns) -> None: ...

    async def run(
        self,
        folder: str,
        command: str,
        *,
        sees: Patterns,
        writes: Patterns,
        timeout_s: float | None,
        env: Mapping[str, str],
    ) -> Ran: ...


class Workspace:
    """An item's folder. Every name is relative to it, with `/` between parts.

    A pattern is a name, which covers the file or the folder that has it and everything in that folder, or it has a `*`,
    which stays within one part of the path, or `**`, which crosses parts. `!` before a pattern leaves out what it
    covers. Every other character stands for itself.

    - `"notes/"`: all that is in this folder
    - `"*.md"`: `a.md`, but not `notes/a.md`
    - `"**/*.md"`: both
    - `"*/"`: all that is in any folder, but not the files and links beside the folders
    - `"app/", "!**/__pycache__/"`: `app/` without what Python leaves there

    A name that leaves the workspace, directly or through a link, raises `FileProblem`. Reading and writing follow a
    link that stays in it. A pattern takes a link for what it is, and does not look behind it.

    A `str` names something in the workspace or in a version, and a `Path` something on this computer.

    What agents and commands make is on the item's machine. The item's input, and what the pipeline's own code puts into
    the workspace, is on this computer. A content travels only when the other side needs it. The names and hashes of all
    files are always here. With Docker, everything is on this computer.

    Await every call, except `at`, `fork` and `version`. In a check made with `def`, await none.
    """

    def __init__(self, line: Line, folder: str = ".") -> None:
        """For minicomb itself. A pipeline gets its workspace, and more of them from `at` and `fork`."""
        self.line = line
        self.folder = folder

    @awaited
    async def read(self, name: str) -> str:
        """The file as UTF-8 text. Its content comes to this computer if it is not here yet. Raise `FileProblem` when
        the file is missing or is not UTF-8."""
        return _text(name, await self.line.read(self.folder, name))

    @awaited
    async def read_bytes(self, name: str) -> bytes:
        """The content of the file, which comes here as with `read`. Raise `FileProblem` when it is missing."""
        return await self.line.read(self.folder, name)

    @awaited
    async def json(self, name: str) -> Any:
        """The file as JSON. It comes here as with `read`. Raise `FileProblem` when it is missing or does not parse."""
        return _json(name, await self.line.read(self.folder, name))

    @awaited
    async def write(self, name: str, content: str | bytes) -> None:
        """Write a file, making its folders. What it had before is replaced. The content is kept on this computer, and
        goes to the item's machine with the next agent or command that starts from these files."""
        await self.line.write(self.folder, name, content)

    @awaited
    async def write_json(self, name: str, value: Any) -> None:
        """Write a value as `json` reads it, with `write`. Raise `ValueError` for not-a-number and infinity, which JSON
        lacks."""
        content = json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        await self.line.write(self.folder, name, content)

    @awaited
    async def files(self, *patterns: str) -> list[str]:
        """The names of the files and links that any pattern covers, or of all, sorted. No content travels.

        ```python
        pages = await ws.files("**/*.md", "!notes/")
        ```
        """
        return [*await self.line.names(self.folder, _several(patterns))]

    @awaited
    async def exists(self, pattern: str) -> bool:
        """Whether there is any such file. A folder with no files in it does not count. No content travels."""
        return bool(await self.line.names(self.folder, checked(pattern)))

    @awaited
    async def hashes(self, *patterns: str) -> dict[str, str]:
        """The SHA-256 of each file `files` lists. A link has `link `, and then that of where it leads. The hashes are
        known already, so no file is read."""
        return {**await self.line.hashes(self.folder, _several(patterns))}

    @awaited
    async def copy(self, source: str | Path, to: str | None = None, *, of: Version | Workspace | None = None) -> None:
        """Make `to` equal a file or a folder. What was there is replaced and not merged.

        A `str` source is a name in this workspace, or in `of`, which is a version, a fork or another workspace of the
        same item. No content is read or sent, so this is quick for a large folder too. The files of
        a version that a service made, such as `trials.logs`, are on this computer, and are read as with a `Path`.

        A `Path` source is a file or folder on this computer. If it is relative, it starts where minicomb was started,
        and not at the pipeline's file. Each call reads all of it and keeps the contents on this computer. As with
        `write`, they go to the item's machine with the next agent or command.

        Without `to`, a `Path` gets its last part as its name, and a `str` from `of` keeps its whole name. So
        `copy(".", of=before)` replaces the whole workspace, and files made since `before` are gone. A `str`
        without `of` needs `to`, and a `Path` takes no `of`: anything else raises `TypeError`.

        Raise `FileProblem` when the source is missing. A link is copied as a link.

        ```python
        await ws.copy("draft.md", "final.md")
        await ws.copy("task", of=before)  # `before` is an earlier `ws.version`.
        await ws.copy(Path(__file__).parent / "template", "task")
        ```
        """
        if isinstance(source, Path):
            if of is not None:
                raise TypeError("a Path is on this computer and not in a version, so leave out one of the two")
            await self.line.bring(self.folder, source, os.path.basename(os.path.abspath(source)) if to is None else to)
            return
        if to is None and of is None:
            raise TypeError(f"say where to copy {source} to, or which version it is to come from")
        files, folder = (of.source, of.folder) if isinstance(of, Version) else ((of or self).line, (of or self).folder)
        await self.line.copy(self.folder, source, source if to is None else to, of=files, of_folder=folder)

    @awaited
    async def remove(self, pattern: str) -> None:
        """Remove the files that the pattern covers. Removing nothing is fine. Versions and forks keep theirs."""
        await self.line.remove(self.folder, checked(pattern))

    @awaited
    async def run(
        self,
        command: str,
        *,
        sees: str | Sequence[str] | None = None,
        writes: str | Sequence[str] | None = (),
        timeout_s: float | None = None,
        env: Mapping[str, str] | None = None,
    ) -> Ran:
        """Run `command` in bash, in a private copy of the folder as it is now, which is `/workspace`.

        With `sees`, it finds only the files that `sees` or `writes` covers. Only what `writes` covers comes back into
        the workspace, so without it, nothing does. `Ran` lists what became of the files. A nonzero exit is a result and
        no error, and so is 124 after `timeout_s`.

        It has the programs of the image in the settings, and nothing that an agent installed or started for itself. If
        it writes into a new folder, it has to make that itself.

        It runs on the item's machine, and only the contents that are not there yet travel. With Docker, it runs in a
        new container, which first gets a copy of all files that it finds. When the machine or the connection fails, it
        runs again from the start, with the files as they were, so what it does outside the sandbox may happen twice.

        ```python
        ran = await ws.run("mkdir -p data && python3 make_data.py", writes="data/", timeout_s=300)
        if ran.exit_code:
            raise Reject(ran.stderr)
        ```
        """
        return await self.line.run(
            self.folder,
            command,
            sees=checked(sees),
            writes=checked(writes),
            timeout_s=timeout_s,
            env=dict(env or {}),
        )

    @awaited
    async def fetch(self, *patterns: str) -> Path:
        """A folder on this computer with a copy of all files, or of those that any pattern covers, for Python that
        needs one. It is there until the call ends that this is in, and what is changed there reaches nobody. A link
        that leads out of the workspace is left out. Contents that are not on this computer yet come from the item's
        machine, so fetch only what you need.

        Never call `os.chdir` to work there, because all items of a run share the current folder.

        ```python
        folder = await ws.fetch("data/")
        draw_chart(folder / "data/prices.csv", folder / "chart.svg")
        await ws.copy(folder / "chart.svg", "images/chart.svg")
        ```
        """
        return await self.line.fetch(self.folder, _several(patterns))

    def at(self, folder: str) -> Workspace:
        """The workspace that starts at `folder`, which need not be there yet. It shares its files with this one, so
        nothing is copied. For an agent, that folder is all of `/workspace`."""
        return Workspace(self.line, _place(self.folder, folder))

    def fork(self) -> Workspace:
        """A workspace of its own that starts with the files as they are now. Changes to either do not reach the other.
        No content is copied, so it costs almost nothing, also with a large folder.

        ```python
        part = ws.fork()
        await writer.work(part, "Translate text.md to French, in fr.md.", writes="fr.md")
        await ws.copy("fr.md", of=part)
        ```
        """
        return Workspace(self.line.fork(), self.folder)

    @property
    def version(self) -> Version:
        """The workspace as it is now. It stays so. No content is copied.

        ```python
        before = ws.version
        await author.work(ws, "Make task/ harder.", writes="task/")
        if not (await verify(ws, checks)).passed:
            await ws.copy("task", of=before)
        ```
        """
        return Version(self.line.version(), self.folder)


@dataclass(frozen=True)
class Version:
    """The files of a workspace at one moment, or a folder that a service made. Its methods are those of `Workspace`
    that change nothing. The files that a service made are on this computer, so to read them, nothing travels."""

    source: Files
    folder: str = "."

    @awaited
    async def read(self, name: str) -> str:
        """As `ws.read`."""
        return _text(name, await self.source.read(self.folder, name))

    @awaited
    async def read_bytes(self, name: str) -> bytes:
        """As `ws.read_bytes`."""
        return await self.source.read(self.folder, name)

    @awaited
    async def json(self, name: str) -> Any:
        """As `ws.json`."""
        return _json(name, await self.source.read(self.folder, name))

    @awaited
    async def files(self, *patterns: str) -> list[str]:
        """As `ws.files`."""
        return [*await self.source.names(self.folder, _several(patterns))]

    @awaited
    async def exists(self, pattern: str) -> bool:
        """As `ws.exists`."""
        return bool(await self.source.names(self.folder, checked(pattern)))

    @awaited
    async def hashes(self, *patterns: str) -> dict[str, str]:
        """As `ws.hashes`. If a service made the files, this reads them."""
        return {**await self.source.hashes(self.folder, _several(patterns))}

    @awaited
    async def fetch(self, *patterns: str) -> Path:
        """As `ws.fetch`."""
        return await self.source.fetch(self.folder, _several(patterns))

    def at(self, folder: str) -> Version:
        """This version, seen from a subfolder, as with `ws.at`."""
        return Version(self.source, _place(self.folder, folder))

    def fork(self) -> Workspace:
        """A workspace that starts with these files. What changes there reaches nobody."""
        return Workspace(self.source.fork(), self.folder)


@dataclass(frozen=True)
class KeptFolder:
    """The files of a folder of this computer that nobody changes any more."""

    path: Path
    by_service: bool = False
    """Whether a service made it, and the pipeline did not name it itself."""

    async def names(self, folder: str, patterns: Patterns) -> Sequence[str]:
        return await asyncio.to_thread(self._names, folder, patterns)

    async def hashes(self, folder: str, patterns: Patterns) -> Mapping[str, str]:
        def hash_all() -> dict[str, str]:
            return {name: content_of(self.path / folder / name).hash for name in self._names(folder, patterns)}

        return await asyncio.to_thread(hash_all)

    async def read(self, folder: str, name: str) -> bytes:
        path = find(self.path, folder, name)
        if path.is_dir():
            raise FileProblem(f"{name} is not a file")
        return await asyncio.to_thread(path.read_bytes)

    async def fetch(self, folder: str, patterns: Patterns) -> Path:
        def copy() -> Path:
            target = new_folder()
            for name in self._names(folder, patterns):
                (target / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(self.path / folder / name, target / name, follow_symlinks=False)
            remove_links_out(target)
            return target

        return await asyncio.to_thread(copy)

    def place(self, folder: str, name: str) -> Path:
        """Where a file or folder is. A link at the end of the name is taken for what it is."""
        way, last = posixpath.split(posixpath.normpath(name))
        return find(self.path, folder, way or ".") / last if last not in (".", "..") else find(self.path, folder, name)

    def fork(self) -> Line:
        raise MinicombError(
            "this folder is no version of the workspace; copy what you need with `ws.copy(..., of=...)`"
        )

    def _names(self, folder: str, patterns: Patterns) -> list[str]:
        top = "" if folder == "." else f"{folder}/"
        inside = (name[len(top) :] for name in files_and_links(self.path) if name.startswith(top))
        return [name for name in inside if covers(patterns, name)]


def kept_version(folder: Path) -> Version:
    """A version of a folder that a service made and nobody changes any more. It stays where it is, and cannot be
    forked."""
    return Version(KeptFolder(folder, by_service=True))


# For a check that runs in a thread


def waiting(files: Workspace | Version) -> Any:
    """The same workspace or version with methods that wait by themselves, for code in another thread. Call this where
    the event loop runs. When a call was cancelled, it raises `asyncio.CancelledError` there."""
    return _Waiting(files, asyncio.get_running_loop())


class _Waiting:
    def __init__(self, files: Workspace | Version, loop: asyncio.AbstractEventLoop) -> None:
        self._files = files
        self._loop = loop

    def __getattr__(self, name: str) -> Any:
        if not callable(getattr(type(self._files), name, None)):
            return self._do(lambda: getattr(self._files, name))

        def call(*args: Any, **named: Any) -> Any:
            plain = {key: _plain(value) for key, value in named.items()}
            return self._do(lambda: getattr(self._files, name)(*map(_plain, args), **plain))

        return call

    def _do(self, use: Callable[[], Any]) -> Any:
        """Do it all in the event loop, because nothing in a line expects two threads."""

        async def do() -> Any:
            found = use()
            return await found if isinstance(found, NotAwaited) else found

        try:
            found = asyncio.run_coroutine_threadsafe(do(), self._loop).result()
        except concurrent.futures.CancelledError:
            raise asyncio.CancelledError from None  # The other one could be caught as an ordinary error.
        return _Waiting(found, self._loop) if isinstance(found, Workspace | Version) else found


def _plain(argument: Any) -> Any:
    return argument._files if isinstance(argument, _Waiting) else argument


def _several(patterns: Sequence[str]) -> Patterns:
    return checked(patterns) if patterns else None


def _place(folder: str, name: str) -> str:
    """The folder `name` of the workspace at `folder`, as seen from the top."""
    place = posixpath.normpath(name)
    if place.startswith(("/", "../")) or place == ".." or "\0" in place:
        raise FileProblem(f"{name!r} leads out of the workspace")
    if "*" in place or place.startswith("!"):
        raise ValueError(f"{name!r} would be a pattern; `at` takes the name of one folder")
    return folder if place == "." else place if folder == "." else f"{folder}/{place}"


def _text(name: str, content: bytes) -> str:
    try:
        return content.decode()
    except UnicodeDecodeError as error:
        raise FileProblem(f"{name} is not UTF-8 text: {error.reason} at byte {error.start}") from error


def _json(name: str, content: bytes) -> Any:
    try:
        return strict_json(_text(name, content))
    except ValueError as error:
        raise FileProblem(f"{name} is not valid JSON: {error}") from error


def strict_json(text: str) -> Any:
    """The JSON value. Raise `ValueError` for anything else, also for `NaN` and `Infinity`, which Python would read, and
    for a value that is nested too deeply for Python."""

    def refuse(constant: str) -> None:
        raise ValueError(f"{constant} is not a JSON value")

    try:
        return json.loads(text, parse_constant=refuse)
    except RecursionError as error:
        raise ValueError("it is nested too deeply") from error
