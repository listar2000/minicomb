"""One running call: a step, loop, `verify`, `solve`, command or check. What is around it, saving it, and ending it."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import sys
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, nullcontext, suppress
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, is_dataclass
from functools import partial
from itertools import count
from pathlib import Path
from typing import Any, Literal
from weakref import WeakKeyDictionary

from minicomb.engine.codec import decode, decode_rejection, encode, encode_rejection, versions_in
from minicomb.engine.events import Event, EventKind
from minicomb.engine.kept import SavedCall, SavedReply
from minicomb.engine.line import (
    branch,
    check_own,
    claiming,
    commit_of,
    commits,
    digest,
    end,
    land,
    land_commits,
    version_at,
)
from minicomb.engine.plugins import Plugins
from minicomb.engine.prices import Prices
from minicomb.engine.record import ItemWriter, KeptSession, OwnPath, RecordWriter
from minicomb.engine.trees import CommitId, Committed
from minicomb.errors import MinicombError, Reject, SettingsError, TransientError
from minicomb.folders import new_folder, scratch
from minicomb.patterns import Patterns
from minicomb.protocols import Message
from minicomb.settings import AgentSettings, ModelSettings, Settings
from minicomb.waiting import in_thread, to_the_end
from minicomb.workspace import KeptFolder, Version, Workspace, kept_version

type Reuse = Literal["always", "until_again", "never"]
"""How long a finished call is reused: always, until `--rejected` starts its item again, or never. One that is
never reused is not saved."""


@dataclass
class Run:
    """What all calls of a run share."""

    settings: Settings
    plugins: Plugins
    record: RecordWriter
    on_event: Callable[[Event], None] | None
    prices: Prices = field(default_factory=Prices)
    replies: Iterator[int] = field(default_factory=lambda: count(1))
    """The numbers for `Event.reply`."""

    def publish(
        self,
        kind: EventKind,
        item: str | None = None,
        step: str | None = None,
        *,
        call: str | None = None,
        reply: int | None = None,
        at: float | None = None,
        **data: Any,
    ) -> None:
        self.show(self.record.add(Event(kind, at or time.time(), item, step, data, call, reply)))

    def show(self, event: Event) -> None:
        """Tell the screen of this command, and not the record."""
        if self.on_event:
            self.on_event(event)


@dataclass(eq=False)
class Life:
    """What all calls of an item share, from one start of it to its end or until its machine is lost."""

    item: ItemWriter
    workspace: Workspace | None = None
    """The one that the pipeline got."""
    left: Workspace | Version | None = None
    """Where the pipeline's own step works, or what it left. It has also what the step does not write."""
    replies_found: int = 0
    """How many replies the last save had that the record does not have as those of a loop."""
    lost: bool = False
    settled: asyncio.Event = field(default_factory=asyncio.Event)
    """Whether the machine is lost, and nothing goes on any more that can do without it."""
    over: asyncio.Event = field(default_factory=asyncio.Event)
    """Whether the calls that still run are being cancelled."""
    _apart: set[Call] = field(default_factory=set)
    """The calls that can do without the machine."""

    async def goes_on(self, call: Call) -> None:
        """Return at once, unless the machine is lost. After that nothing new starts, so then this waits until the item
        is cancelled."""
        if self.lost and call not in self._apart:
            await self.over.wait()
            raise asyncio.CancelledError

    def lose(self) -> None:
        self.lost = True
        self._look()

    def let_finish(self, call: Call) -> None:
        """Let a call that needs nothing on the machine finish, also when that is lost from now on."""
        if not self.lost:
            self._apart.add(call)

    def has_finished(self, call: Call) -> None:
        self._apart.discard(call)
        self._look()

    def _look(self) -> None:
        if self.lost and not self._apart:
            self.settled.set()


@dataclass
class _Text:
    """What is being written in one reply. Two replies of a call can run at once, so each has its own."""

    reply: int | None = None
    """What `Event.reply` says, or None outside a reply."""
    waiting: str = ""
    """The end of it, which may be the start of a key."""


@dataclass(eq=False)
class Call:
    """A call that is running, or an item, which is around all its calls."""

    run: Run
    life: Life
    name: str = ""
    step: str | None = None
    """The steps around it, and itself if it is one. `Event.step` says how they are written."""
    outer: str | None = None
    """What `Event.call` says: the call that its step made, which is this one or is around it."""
    around: Call | None = None
    is_step: bool = False
    saves_inner: bool = True
    """Whether the calls in it are saved. If not, they are a part of this one."""
    given: Mapping[str, Any] = field(default_factory=dict)
    """Its arguments by name, which may not change while it runs."""
    key: str = ""
    """What `SavedCall.key` says, once it is known that this call may be saved."""
    scope: str = ""
    """Which step this is, for the keys of the calls in it: a hash of its name, its folder, its arguments and the steps
    around it, and its number among equal steps. It has neither the source nor the files, so an edit of a step keeps
    what is saved in it."""
    has_key: asyncio.Event = field(default_factory=asyncio.Event)
    """Whether `key` is set, or never will be."""
    before: Call | None = None
    """The call of the same name that started before this one in the same call, until this one has its key."""
    last: dict[str, Call] = field(default_factory=dict)
    """The call in this one that started last, for each name."""
    saved: SavedCall | None = None
    """What the record has of this call so far."""
    returned: tuple[Any, ...] = ()
    """The value, as soon as only cleaning up is left to do."""
    replies: list[SavedReply] = field(default_factory=list)
    """Those of a loop, also from earlier runs."""
    has_calls: bool = False
    """Whether it made a call that keeps it from being saved as one. A command does not."""
    has_saved: bool = False
    """Whether the record has a result of a call in it."""
    ended: bool = False
    may_go_on: bool = False
    """Whether it ended because it was stopped, or by an error that may pass. Then its agents can go on later."""
    names: Counter[str] = field(default_factory=Counter)
    uses: set[str] = field(default_factory=set)
    """The settings tables it depends on, such as `agent.writer`."""
    steps: set[str] = field(default_factory=set)
    """What `SavedCall.steps` says."""
    messages: list[Message] = field(default_factory=list)
    sessions: dict[object, KeptSession] = field(default_factory=dict)
    """Each session with an agent, as its harness keeps it."""
    closers: list[Callable[[], Awaitable[None]]] = field(default_factory=list)
    _versions_given: list[Version] = field(default_factory=list)
    texts: list[_Text] = field(default_factory=list)
    task: asyncio.Task[Any] | None = None
    tasks: WeakKeyDictionary[asyncio.Task[Any], int] = field(default_factory=WeakKeyDictionary)
    """The tasks that work inside this call, and how often each had been cancelled when it last joined. Its own task can
    be one of them."""

    @property
    def item(self) -> ItemWriter:
        return self.life.item

    def open(self, name: str, *, is_step: bool = False, is_command: bool = False) -> Call:
        """A new call inside this one."""
        self.check_running()
        self.join()
        self.has_calls = self.has_calls or not is_command
        self.names[name] += 1
        numbered = name if self.names[name] == 1 else f"{name}#{self.names[name]}"
        return Call(
            self.run,
            self.life,
            name,
            step=self.step if not is_step else f"{self.step}/{numbered}" if self.step else numbered,
            outer=None if is_step else self.outer or numbered,
            around=self,
            is_step=is_step,
            saves_inner=self.saves_inner and is_step,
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
        ws: Workspace | None,
        arguments: Mapping[str, Any],
        body: Callable[[Any, SavedReply | None], Awaitable[T]],
        *,
        sees: Sequence[Patterns] = (),
        writes: Sequence[Patterns] = (),
        only: Patterns = None,
        reuse: Callable[[T], Reuse],
    ) -> T:
        """Do the work of this call, or reuse a saved one, as `saved_call` says. What it changed lands only where `only`
        covers it."""
        assert self.around
        if self.around.saves_inner:
            self.before, self.around.last[self.name] = self.around.last.get(self.name), self
        await self.life.goes_on(self)
        try:
            if ws:
                assert self.life.workspace
                check_own(ws, self.life.workspace)
            with claiming(ws, *writes) if ws else nullcontext():
                mine = await branch(ws, may_change=only) if ws else None
                if self.around.around is None:
                    self.life.left = mine
                return await self._make(ws, mine, arguments, body, sees, only, reuse)
        finally:
            self.has_key.set()
            self.around.has_saved |= self.saved is not None
            self.life.has_finished(self)

    async def _make(self, ws: Any, mine: Any, arguments: Any, body: Any, sees: Any, only: Any, reuse: Any) -> Any:
        start = None
        if self.around and self.around.saves_inner:
            await to_the_end(self._take_key(mine, arguments, sees))
            same = (saved for saved in self.item.kept.calls.values() if saved.key == self.key)
            self.saved = next(
                (it for it in same if it.scope in ("", self.scope) and it.uses == self._versions(it.uses)), None
            )
        if self.saved and self.saved.outcome == "cut off":
            self.replies = [*self.saved.replies]
            self.uses |= self.saved.uses.keys()
            self.steps |= {*self.saved.steps}
            if self.replies:
                start = self.replies[-1]
                await land_commits(mine, start.base, start.commit)
        elif self.saved:
            try:
                result = self._load(self.saved)
            except LookupError:
                pass  # Something in the result is gone, such as a class or a folder, so make the call again.
            else:
                self.publish("call_reused", name=self.name)
                if self.saved.end and self.life.left is mine:
                    self.life.left = version_at(mine, self.saved.end, mine.folder)
                if isinstance(result, Reject):
                    raise result
                if self.saved.base and self.saved.end:
                    self.emit_commit(await land_commits(ws, self.saved.base, self.saved.end, only=only))
                return result

        before, stopped = self._given_now(), None
        try:
            async with self.running():
                value = await body(mine, start)
        except Reject as rejection:
            if self._is_whole():
                self._check_given(before)
                left = commits(mine) if mine and self.life.left is mine else None
                if (saved := await self._save_rejection(rejection, left)) is not rejection:
                    raise saved from rejection
            raise
        except asyncio.CancelledError as error:
            if not self.returned or error.__cause__:  # The cause is why it could not clean up.
                raise
            [value], stopped = self.returned, error
        finally:
            if mine:
                await end(mine)
        if self._is_whole() and (how_long := reuse(value)) != "never":
            self._check_given(before)
            changed = commits(mine) if mine else None
            if await self._save("done", value, changed=changed, until_again=how_long == "until_again"):
                value = self._as_saved(value)
        if stopped:
            raise stopped
        if mine:
            self.emit_commit(await land(mine, ws, only=only))
        return value

    async def _take_key(self, mine: Any, arguments: Any, sees: Any) -> None:
        """Set `key` and `scope`. Equal calls are numbered in the order in which they started, which is the same in a
        later run."""
        assert self.around
        alike, scope = await self._hashes(mine, arguments, sees)
        while self.before:  # One that ended without a key says nothing of those before it.
            await self.before.has_key.wait()
            self.before = None if self.before.key else self.before.before
        self.key = self.around.numbered(alike)
        if self.is_step:
            self.scope = self.around.numbered(scope)
        self.has_key.set()

    def numbered(self, alike: str) -> str:
        """A name for something in this call. Those that are `alike` get different ones, by their order."""
        name = _hash([self.scope, alike])
        self.names[name] += 1
        return f"{name}-{self.names[name]}"

    async def _hashes(
        self, mine: Workspace | None, arguments: Mapping[str, Any], sees: Sequence[Patterns]
    ) -> tuple[str, str]:
        """A hash of all that the result depends on, except for the settings, and one for `scope`."""
        given, contents = dict(arguments), {}
        for version in versions_in(given):
            source = version.source
            if isinstance(source, KeptFolder) and source.by_service and self.item.path_of(source.path) is None:
                told = "was made for another item; copy what you need of it into the workspace first, with `ws.copy`"
                raise TypeError(f"{source.path} {told}")
            contents[id(version)] = await digest(version, None)
        seen = {patterns: await digest(mine, patterns) for patterns in dict.fromkeys(sees)} if mine else {}
        locate = partial(self._locate, given=True)
        encoded, own = (
            encode(some, lambda version: contents[id(version)], locate) for some in (given, dict(self.given))
        )
        whole = [self.name, mine and mine.folder, encoded, [seen[patterns] for patterns in sees if mine]]
        return _hash(whole), _hash([self.name, mine and mine.folder, own])

    def name_session(self, agent: AgentSettings, about: Any) -> str:
        """A name for a session with an agent. When the item starts again, it gets the same one if the same agent begins
        in the same call with the same (`about`). Those that are alike there are numbered in the order of this call."""
        call = self
        while call.around and not call.key:  # In a check, it is the call that is checked, after so many replies.
            call = call.around
        attempt = None if call is self else len(call.replies)
        of_agent = [agent.name, agent.harness, agent.model, agent.options, agent.privileged]
        alike = _hash([self.item.kept.redone, call.key, attempt, of_agent, about])
        call.names[alike] += 1
        return _hash([alike, call.names[alike]])[:32]

    def _load(self, saved: SavedCall, *, must_exist: bool = True) -> Any:
        """The value that it returned, or the `Reject` that it raised. Raise `LookupError` when a class or a function in
        it is not in the code any more, or when a folder of the item is gone. With `must_exist`, also when
        what a path there led to is."""

        def load(told: Mapping[str, str]) -> Version:
            if "path" in told:
                return kept_version(self.item.folder_at(told["path"])).at(told["folder"])
            assert self.life.workspace
            return version_at(self.life.workspace, told["commit"], told["folder"])

        def find(told: str | Mapping[str, Any]) -> Path:
            if isinstance(told, str):
                return Path(told)
            return self.item.path_at(OwnPath(*told["in_item"]), must_exist=must_exist)

        if saved.rejection:
            return decode_rejection(saved.rejection, saved.result, load, find)
        return decode(saved.result, load, find)

    def _as_saved(self, value: Any) -> Any:
        """A value or a `Reject` as a later run gets it, which is without keys, so that both do the same with it."""
        assert self.saved
        with suppress(LookupError):  # Then no later run reuses it.
            return self._load(self.saved, must_exist=False)
        return value

    def _given_now(self) -> dict[str, str]:
        """`given` as text, to notice when it changes."""

        def number(version: Version) -> int:
            if version not in self._versions_given:
                self._versions_given.append(version)
            return self._versions_given.index(version)

        return {name: json.dumps(encode(value, number), sort_keys=True) for name, value in self.given.items()}

    def _check_given(self, before: Mapping[str, str]) -> None:
        """Raise `MinicombError` when an argument changed during this call, which is about to be saved. A run that
        reuses it would go on with the argument as it was."""
        if changed := [name for name, now in self._given_now().items() if now != before[name]]:
            raise MinicombError(
                f"`{changed[0]}` changed while {self.name} ran, and a later run that reuses this call would not change "
                "it; give the new value back instead"
            )

    def check_value(self, value: Any) -> None:
        """Raise `TypeError` for a value that minicomb cannot save, or could not read back to reuse this call."""
        nothing: Any = None
        encoded = encode(value, lambda _: nothing)
        json.dumps(encoded)  # Python refuses to write a number of more than 4300 digits.
        if self._is_whole():
            try:
                decode(encoded, lambda _: nothing)
            except LookupError as error:
                raise TypeError(
                    f"minicomb could not read this value back: {error}. Define it at the top of a module."
                ) from error

    def _versions(self, uses: Iterable[str]) -> dict[str, str | None]:
        return {table: _version(self.run.plugins, table) for table in sorted(uses)}

    def _is_whole(self) -> bool:
        """Whether to save this call, with everything it did. A step with calls in it runs again and reuses those."""
        return bool(self.key) and not (self.is_step and self.has_calls)

    async def save_reply(self, mine: Workspace, attempts: int, text: str) -> None:
        """Save where a loop goes on if it is cut off after this."""
        if self.key:
            self.replies.append(SavedReply(*commits(mine), attempts, text))
            await self._save("cut off")

    async def save_start(self, value: Any) -> None:
        """Save what the same call needs to go on if it is cut off after this, or None if it has to start anew."""
        if self.key:
            await self._save("cut off", value)

    def started(self) -> Any:
        """What `save_start` saved last, also in an earlier run, or None."""
        if self.saved and self.saved.outcome == "cut off" and not self.replies:
            with suppress(LookupError):
                return self._load(self.saved)
        return None

    async def _save_rejection(self, rejection: Reject, left: tuple[CommitId, CommitId] | None) -> Reject:
        """Save it, and return what a later run gets."""
        try:
            if await self._save("rejected", rejection, changed=left, until_again=True):
                return self._as_saved(rejection)
        except TypeError:  # A class of the pipeline's own can hold something that minicomb cannot save.
            pass
        return rejection

    async def _save(
        self,
        outcome: Literal["done", "rejected", "cut off"],
        result: Any = None,
        *,
        changed: tuple[CommitId, CommitId] | None = None,
        until_again: bool = False,
    ) -> bool:
        """Save this call as it is now, in place of what the record had of it. Return whether a key was taken out of the
        result."""
        told: dict[int, dict[str, str]] = {}
        for version in versions_in(vars(result) if isinstance(result, Reject) else result):
            told[id(version)] = self._place_of(version)
        rejection, problems = None, ()
        if isinstance(result, Reject):
            rejection, encoded = encode_rejection(result, lambda version: told[id(version)], self._locate)
            problems = result.problems
        else:
            encoded = encode(result, lambda version: told[id(version)], self._locate)
        base, end = changed if changed and changed[0] != changed[1] else (None, None)
        folder = self.saved.folder if self.saved else self.item.new_call(self.name)
        call = SavedCall(
            folder,
            self.name,
            self.step or "",
            self.key,
            self.scope if self.has_saved else "",
            self._versions(self.uses),
            outcome,
            until_again,
            base,
            end,
            [place["commit"] for place in told.values() if "commit" in place],
            [*self.replies],
            sorted(self.steps),
            problems,
            rejection,
            encoded,
        )
        # The event first, because it is what a later run needs, and the sessions are for people.
        self.publish("call_saved", **{name: value for name, value in vars(call).items() if name != "step"})
        self.saved = self.item.kept.calls[folder]
        messages = () if outcome == "cut off" else self.messages
        await in_thread(self.item.write_sessions, folder, messages, [*self.sessions.values()])
        return self.saved.result != encoded

    def _place_of(self, version: Version) -> dict[str, str]:
        """How the record names a version."""
        if not isinstance(version.source, KeptFolder):
            assert self.life.workspace
            check_own(version, self.life.workspace)
            return {"commit": commit_of(version), "folder": version.folder}
        if path := self.item.path_of(version.source.path):
            return {"path": path, "folder": version.folder}
        raise TypeError(
            f"minicomb cannot save a version of {version.source.path}, which is not in the item's folder of the record"
        )

    def _locate(self, path: Path, *, given: bool = False) -> str | dict[str, Any]:
        """How the record names a path. One in the item's folder starts there, so that the record can be moved. In an
        argument (`given`) only its name counts, because a step may make the file that it is given."""
        own = self.item.own_path(path)
        return str(path) if own is None else {"in_item": own.name if given else [*own]}

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        """Make this the current call. At the end, stop everything that is left of it, and delete the folders that it
        made on this computer.

        An error that a `TaskGroup` wrapped comes out as it was, so that `except Reject` works around a step that uses
        one.
        """
        self.task = asyncio.current_task()
        folder = new_folder()
        call, text, own = _current.set(self), _text.set(self._new_text()), scratch.set(folder)
        errors: list[Exception] = []
        try:
            yield
        except ExceptionGroup as group:
            errors.append(unwrapped(group))
        except SystemExit as error:  # A command-line library may raise it, and it would end the whole run.
            errors.append(MinicombError(f"sys.exit({error.code!r}) was called").with_traceback(error.__traceback__))
        finally:
            why = errors[0] if errors else sys.exception()
            self.may_go_on = may_pass(why)
            try:
                errors += await to_the_end(self._end())
            finally:
                _current.reset(call)
                _text.reset(text)
                scratch.reset(own)
                await in_thread(shutil.rmtree, folder, ignore_errors=True)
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
                except asyncio.CancelledError:  # Nobody cancels this task, so the machine of what was open is lost.
                    pass
            else:
                return errors

    async def _end(self) -> list[Exception]:
        errors = await self._end_inner()
        self.ended = True
        for text in self.texts:
            self._write_rest(text)
        if self.around and not self.around.saves_inner:
            self.around.uses |= self.uses
            self.around.steps |= self.steps | ({self.name} if self.is_step else set())
            self.around.messages += self.messages
            self.around.sessions |= self.sessions
        return errors

    def emit(self, kind: EventKind, data: Mapping[str, Any]) -> None:
        text = _text.get() or self._new_text()
        if kind == "text":
            ready, text.waiting = self.run.record.secrets.clean_start(text.waiting + data["text"])
            if ready:
                self.publish("text", reply=text.reply, text=ready)
            return
        if kind != "usage":  # It can come in the middle of a text, and then the next piece may complete a key.
            self._write_rest(text)
        if kind in ("reply_started", "service_started"):
            text = self._new_text(next(self.run.replies))
            _text.set(text)
        self.publish(kind, reply=text.reply, **data)
        if kind in ("reply_ended", "service_ended"):
            _text.set(self._new_text())

    def emit_commit(self, made: Committed) -> None:
        """Say what became of the files, unless nothing did."""
        if made.changed.count or made.put_back.count or made.left_out.count:
            self.emit("committed", asdict(made))

    def publish(self, kind: EventKind, *, reply: int | None = None, **data: Any) -> None:
        self.run.publish(kind, self.item.id, self.step, call=self.outer, reply=reply, **data)

    def _new_text(self, reply: int | None = None) -> _Text:
        self.texts.append(_Text(reply))
        return self.texts[-1]

    def _write_rest(self, text: _Text) -> None:
        if text.waiting:
            self.publish("text", reply=text.reply, text=text.waiting)
            text.waiting = ""


_current: ContextVar[Call | None] = ContextVar("minicomb_call", default=None)
_text: ContextVar[_Text | None] = ContextVar("minicomb_text", default=None)

_CLOSE_LIMIT_S = 120
"""How long closing one thing may take. A sandbox provider that never answers would otherwise keep a run from ending."""


def running_call() -> Call | None:
    """The current call, if there is one and it has not ended."""
    call = _current.get()
    return None if call is None or call.ended else call


def current_call() -> Call:
    call = _current.get()
    if call is None:
        raise MinicombError("this works only in a run; start one with `minicomb run`")
    return call


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _version(plugins: Plugins, table: str) -> str | None:
    """A hash of what a saved call depends on in a table such as `agent.writer`, or None if there is none for it."""
    kind, _, name = table.partition(".")
    try:
        if kind == "service":
            service = plugins.get("service", name)
            options = service.options
            return _hash([service._source, asdict(options) if is_dataclass(options) else options])
        used: ModelSettings = getattr(plugins.settings, kind)(name)
    except (SettingsError, KeyError):  # The pipeline has no such service any more.
        return None
    limit = used.reply_timeout_s if isinstance(used, AgentSettings) and used.service else None
    return _hash([getattr(used, "harness", None), used.model, used.options, limit])


def may_pass(error: BaseException | None) -> bool:
    """Whether it was a stop, or an error after which the same can work later."""
    if isinstance(error, ExceptionGroup):
        error = unwrapped(error)
    return isinstance(error, asyncio.CancelledError | TransientError)


def unwrapped(group: ExceptionGroup[Exception]) -> Exception:
    """The error that a `TaskGroup` wrapped. Of several, one that is no `Reject` counts first, because it fails the
    item."""
    rejections, others = group.split(Reject)
    error: Exception | None = others or rejections
    while isinstance(error, ExceptionGroup):
        error = error.exceptions[0]
    assert error
    return error
