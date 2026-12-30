"""One running call: a step, loop, `verify`, `solve` or check. What it is a part of, saving it, and ending it."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterable, Iterator, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from weakref import WeakKeyDictionary

from minicomb.engine.codec import decode, encode, fingerprint
from minicomb.engine.events import Event, EventKind
from minicomb.engine.plugins import Plugins
from minicomb.engine.record import ItemWriter, RecordWriter, SavedCall, Session, can_be_raised_again
from minicomb.errors import MinicombError, Reject, SettingsError
from minicomb.protocols import Message
from minicomb.settings import Settings
from minicomb.workspace import Workspace, copies, new_folder


@dataclass(frozen=True)
class Start:
    """Where a loop that has run before goes on."""

    files: Workspace
    """The files after its last turn. They belong to the record, so work on a fork."""
    attempts: int
    """The attempts it has used up. A loop that was rejected gets all of them again, so for it this is 0."""


type Reuse = Literal["always", "until_again", "never"]
"""How long a finished call is reused: always, until `--again rejected` starts its item again, or never. One that is
never reused is not saved."""


@dataclass
class Run:
    """What all calls of a run share."""

    settings: Settings
    plugins: Plugins
    record: RecordWriter
    on_event: Callable[[Event], None] | None
    changing: set[Path] = field(default_factory=set)
    """The workspaces that a call is changing now."""
    stopping: bool = False
    """Whether the items are being cancelled, so that none of them has ended."""
    turns: Iterator[int] = field(default_factory=lambda: count(1))
    """The numbers for `Event.turn`."""
    answered: dict[tuple[str, str], float] = field(default_factory=dict)
    """When someone last said what an answer took, by `time.monotonic`, for each provider and model."""

    def publish(
        self,
        kind: EventKind,
        item: str | None = None,
        step: str | None = None,
        *,
        call: str | None = None,
        turn: int | None = None,
        **data: Any,
    ) -> None:
        event = self.record.add(Event(kind, time.time(), item, step, data, call, turn))
        if self.on_event:
            self.on_event(event)


@dataclass
class _Text:
    """What is being written in one turn. Two turns of a call can run at once, so each has its own."""

    turn: int | None = None
    """What `Event.turn` says, or None outside a turn."""
    waiting: str = ""
    """The end of it, which may be the start of a key."""


@dataclass(eq=False)
class Call:
    """A call that is running, or an item, which is around all its calls."""

    run: Run
    item: ItemWriter
    name: str = ""
    place: str = ""
    """Where it is in the item, such as `field_guide/draft#2/writer.work`."""
    step: str | None = None
    """The steps around it, and itself if it is one. `Event.step` says how they are written."""
    outer: str | None = None
    """What `Event.call` says: the call that its step made, which is this one or is around it."""
    around: Call | None = None
    is_step: bool = False
    saves_inner: bool = True
    """Whether the calls in it are saved. If not, they are a part of this one."""
    own: tuple[Path, PurePosixPath] | None = None
    """For a step on the item's own files: its private copy, and the folder of the item's workspace it stands for."""
    key: str = ""
    """What `SavedCall.key` says, once it is known that this call may be saved."""
    saved: SavedCall | None = None
    """What the record has of this call so far."""
    made: Workspace | None = None
    """The files that a step made. The workspace gets them after they are saved, so that nothing can fail any more."""
    cleans: bool = True
    """Whether saving may replace a key in the files themselves. Not when they are, or go to, a folder of the user's."""
    has_calls: bool = False
    ended: bool = False
    names: Counter[str] = field(default_factory=Counter)
    uses: set[str] = field(default_factory=set)
    """The settings tables it depends on, such as `agent.writer`."""
    messages: list[Message] = field(default_factory=list)
    sessions: dict[object, Session] = field(default_factory=dict)
    """Each chat with an agent, as its harness keeps it."""
    closers: list[Callable[[], Awaitable[None]]] = field(default_factory=list)
    texts: list[_Text] = field(default_factory=list)
    task: asyncio.Task[Any] | None = None
    tasks: WeakKeyDictionary[asyncio.Task[Any], int] = field(default_factory=WeakKeyDictionary)
    """The tasks that work inside this call, and how often each had been cancelled when it last joined. Its own task can
    be one of them."""

    def open(self, name: str, *, is_step: bool = False) -> Call:
        """A new call inside this one."""
        self.check_running()
        self.join()
        self.has_calls = True
        self.names[name] += 1
        numbered = name if self.names[name] == 1 else f"{name}#{self.names[name]}"
        return Call(
            self.run,
            self.item,
            name,
            place=f"{self.place}/{numbered}" if self.place else numbered,
            step=self.step if not is_step else f"{self.step}/{numbered}" if self.step else numbered,
            outer=None if is_step else self.outer or numbered,
            around=self,
            is_step=is_step,
            saves_inner=self.saves_inner and is_step,
            cleans=self.cleans,
        )

    def check_running(self) -> None:
        if self.ended:
            raise MinicombError("the step or check that this was called from has ended")

    def join(self) -> None:
        """Let the end of this call cancel the current task."""
        if task := asyncio.current_task():
            # Not always 0: in Python 3.12, a `TaskGroup` that failed leaves its task counted as cancelled.
            self.tasks[task] = task.cancelling()

    async def make[T](
        self,
        ws: Workspace,
        arguments: Mapping[str, Any],
        body: Callable[[Start | None], Awaitable[T]],
        reuse: Callable[[T], Reuse],
    ) -> T:
        """Do the work of this call, or reuse a saved one, as `saved_call` says."""
        mine = new_folder()
        token = copies.set(mine)
        result: Any = None
        try:
            result = await self._make(ws, arguments, body, reuse)
            return result
        except Exception as error:
            result = vars(error)  # Such as the workspace of a `Reject`.
            raise
        finally:
            copies.reset(token)
            await in_thread(_delete_copies, mine, result)

    async def _make(self, ws: Workspace, arguments: Any, body: Any, reuse: Callable[[Any], Reuse]) -> Any:
        start = None
        self.cleans = self.cleans and self.item.owns(ws)
        if self.around and self.around.saves_inner:
            self.key = await in_thread(_key, self.name, ws, arguments)
            self.saved = self.item.claim(self.key, self.place, lambda saved: saved.uses == self._versions(saved.uses))
        if self.saved and self.saved.outcome == "cut off":
            start = Start(self.saved.files, self.saved.attempts or 0)
            self.uses |= self.saved.uses.keys()
        elif self.saved:
            try:
                result = await in_thread(self.saved.load)
            except LookupError:
                pass  # Something in the result is gone, such as a class or a folder, so make the call again.
            else:
                self.publish("call_reused", name=self.name)
                if isinstance(result, Reject):
                    raise result  # It left `ws` as it was.
                await in_thread(ws.adopt, self.saved.files)
                return result

        try:
            async with self.running():
                value = await body(start)
        except Reject as rejection:
            if self._is_whole() and can_be_raised_again(rejection):
                attempts = 0 if rejection.workspace else None
                await self.save("rejected", rejection.workspace or ws, rejection, attempts=attempts, until_again=True)
            raise
        if self._is_whole() and (how_long := reuse(value)) != "never":
            await self.save("done", self.made or ws, value, until_again=how_long == "until_again")
        if self.made:
            await in_thread(ws.adopt, self.made)
        return value

    def check_value(self, value: Any) -> None:
        """Raise `TypeError` for a value that minicomb cannot save, or could not read back to reuse this call."""
        encoded = encode(value, lambda _: "")
        json.dumps(encoded)  # Python refuses to write a number of more than 4300 digits.
        if self._is_whole():
            try:
                decode(encoded, lambda _: Workspace(Path()))
            except LookupError as error:
                raise TypeError(
                    f"minicomb could not read this value back: {error}. Define it at the top of a module."
                ) from error

    def _versions(self, uses: Iterable[str]) -> dict[str, str | None]:
        return {table: _version(self.run.settings, table) for table in sorted(uses)}

    def _is_whole(self) -> bool:
        """Whether to save this call, with everything it did. A step with calls in it runs again and reuses those."""
        return bool(self.key) and not (self.is_step and self.has_calls)

    async def save(
        self,
        outcome: Literal["done", "rejected", "cut off"],
        files: Workspace,
        result: Any = None,
        *,
        attempts: int | None = None,
        until_again: bool = False,
    ) -> None:
        """Save this call as it is now, in place of what the record had of it."""
        call = SavedCall(
            self.name, self.step or "", self.place, self.key, self._versions(self.uses), outcome, until_again, attempts
        )
        before, chat = self.saved, () if outcome == "cut off" else self.messages

        def save() -> None:
            mine = files if self.cleans else files.fork()
            self.saved = self.item.save(call, mine, result, chat, [*self.sessions.values()], replaces=before)

        try:
            await in_thread(save)
        finally:
            if self.saved and self.saved is not before:  # Also when this was cancelled meanwhile.
                self.publish("call_saved", folder=self.saved.folder.name)

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        """Make this the current call. At the end, stop everything that is left of it.

        An error that a `TaskGroup` wrapped comes out as it was, so that `except Reject` works around a step that uses
        one.
        """
        self.task = asyncio.current_task()
        call, text = _current.set(self), _text.set(self._new_text())
        errors: list[Exception] = []
        try:
            yield
        except ExceptionGroup as group:
            errors.append(unwrapped(group))
        except SystemExit as error:  # A command-line library may raise it, and it would end the whole run.
            errors.append(MinicombError(f"sys.exit({error.code!r}) was called").with_traceback(error.__traceback__))
        finally:
            try:
                errors += await to_the_end(self._end())
            finally:
                _current.reset(call)
                _text.reset(text)
        if errors:
            raise errors[0]

    async def end_inner(self) -> None:
        """Cancel the calls that still run inside this one, and close what it opened."""
        if errors := await to_the_end(self._end_inner()):
            raise errors[0]

    async def _end_inner(self) -> list[Exception]:
        """The same, and return what went wrong, so that one error does not keep something else open."""
        errors: list[Exception] = []
        mine = {self.task, asyncio.current_task()}
        while True:
            if running := {task for task in self.tasks if not task.done()} - mine:
                for task in running:
                    if task.cancelling() <= self.tasks[task]:  # A second time would interrupt it while it cleans up.
                        task.cancel()
                await asyncio.wait(running)
            elif self.closers:
                try:
                    async with asyncio.timeout(_CLOSE_LIMIT_S):
                        await self.closers.pop()()
                except Exception as error:
                    errors.append(error)
            else:
                return errors

    async def _end(self) -> list[Exception]:
        errors = await self._end_inner()
        self.ended = True
        for text in self.texts:
            self._write_rest(text)
        if self.around and not self.around.saves_inner:
            self.around.uses |= self.uses
            self.around.messages += self.messages
            self.around.sessions |= self.sessions
        return errors

    def place_of(self, ws: Workspace) -> PurePosixPath | None:
        """Which folder of the item's workspace `ws` stands for, or None for a fork."""
        if self.own is None or not ws.path.is_relative_to(self.own[0]):
            return None
        return self.own[1] / ws.path.relative_to(self.own[0]).as_posix()

    def emit(self, kind: EventKind, data: Mapping[str, Any]) -> None:
        text = _text.get()
        if kind == "text":
            ready, text.waiting = self.run.record.secrets.clean_start(text.waiting + data["text"])
            if ready:
                self.publish("text", turn=text.turn, text=ready)
            return
        if kind != "usage":  # It can come in the middle of a text, and then the next piece may complete a key.
            self._write_rest(text)
        if kind in ("turn_started", "solve_started"):
            text = self._new_text(next(self.run.turns))
            _text.set(text)
        self.publish(kind, turn=text.turn, **data)
        if kind in ("turn_ended", "solve_ended"):
            _text.set(self._new_text())

    def publish(self, kind: EventKind, *, turn: int | None = None, **data: Any) -> None:
        self.run.publish(kind, self.item.id, self.step, call=self.outer, turn=turn, **data)

    def _new_text(self, turn: int | None = None) -> _Text:
        self.texts.append(_Text(turn))
        return self.texts[-1]

    def _write_rest(self, text: _Text) -> None:
        if text.waiting:
            self.publish("text", turn=text.turn, text=text.waiting)
            text.waiting = ""


_current: ContextVar[Call | None] = ContextVar("minicomb_call", default=None)
_text: ContextVar[_Text] = ContextVar("minicomb_text")

_CLOSE_LIMIT_S = 120
"""How long closing one thing may take. A sandbox provider that never answers would otherwise keep a run from ending."""


def current_call() -> Call:
    call = _current.get()
    if call is None:
        raise MinicombError("this works only in a run; start one with `minicomb run`")
    return call


async def in_thread[**P, T](work: Callable[P, T], *arguments: P.args, **named: P.kwargs) -> T:
    """Do work on files in a thread, so that it does not hold up the event loop. A thread cannot be stopped, so a
    cancellation comes through when the work is done."""
    return await to_the_end(asyncio.to_thread(work, *arguments, **named))


async def to_the_end[T](work: Coroutine[Any, Any, T]) -> T:
    """Await `work` to its end, however often this is cancelled meanwhile, and only then raise the cancellation.

    Use it for what may not stay half done, such as swapping files or stopping a sandbox. The end of a call does not
    stop `work` either, so give it a limit of its own if it could hang.
    """
    task = asyncio.create_task(work)  # No call knows this task, so none cancels it.
    cancelled = None
    while not task.done():
        try:
            await asyncio.wait([task])
        except asyncio.CancelledError as error:
            cancelled = error
    if cancelled:
        raise cancelled from task.exception()
    return task.result()


def workspaces_in(value: Any) -> list[Workspace]:
    """The workspaces in an argument or a value. Raise `TypeError` when minicomb cannot save it."""
    found: list[Workspace] = []

    def note(ws: Workspace) -> str:
        found.append(ws)
        return ""

    encode(value, note)
    return found


def _delete_copies(folder: Path, result: Any) -> None:
    """Delete the copies of workspaces that a call made in `folder`, except those in its result."""
    try:
        needed = [ws.path for ws in workspaces_in(result)]
    except TypeError:
        return  # An error can hold anything.
    for copy in folder.iterdir():
        if not any(path.is_relative_to(copy) for path in needed):
            shutil.rmtree(copy, ignore_errors=True)
    if not needed:
        shutil.rmtree(folder, ignore_errors=True)


def hash_of(files: Workspace) -> str:
    """It differs when anything in the files does that a saved call depends on."""
    return _hash(fingerprint(files))


def _key(name: str, ws: Workspace, arguments: Mapping[str, Any]) -> str:
    return _hash([name, hash_of(ws), encode(dict(arguments), hash_of)])


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _version(settings: Settings, table: str) -> str | None:
    """A hash of what a saved call depends on in a table such as `agent.writer`, or None if there is none for it."""
    kind, _, name = table.partition(".")
    try:
        used = settings.agent(name) if kind == "agent" else settings.llm(name)
    except SettingsError:
        return None
    return _hash([getattr(used, "harness", None), used.model, used.options])


def unwrapped(group: ExceptionGroup[Exception]) -> Exception:
    """The error that a `TaskGroup` wrapped. Of several, one that is no `Reject` counts first, because it fails the
    item."""
    rejections, others = group.split(Reject)
    error: Exception | None = others or rejections
    while isinstance(error, ExceptionGroup):
        error = error.exceptions[0]
    assert error
    return error
