"""The record: the folder that holds everything a run did. See docs/record.md.

`open_record` reads one, also while commands write into it. `new_items` and `make_item` begin one, and `RecordWriter` is
for `runner` and `context`. Whoever writes into the folder of an item has the lock on its events, so that several
commands can work in one record. What is written is either there as a whole or not at all, because it gets its name
last. A name that starts with a dot is unfinished work or waste.
"""

from __future__ import annotations

import fcntl
import heapq
import itertools
import json
import os
import re
import shlex
import shutil
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, fields, is_dataclass, replace
from importlib.metadata import version
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple
from uuid import uuid4

from minicomb.engine.events import Event, ItemState, RunState, fold
from minicomb.engine.home import aside
from minicomb.engine.inputs import Entry, input_file, is_name
from minicomb.engine.kept import Kept
from minicomb.engine.parts import ItemVersion, Parts
from minicomb.engine.secrets import Secrets
from minicomb.errors import MinicombError, SettingsError, instead, nearest
from minicomb.folders import copy_folder
from minicomb.protocols import Message
from minicomb.settings import Settings
from minicomb.workspace import Version

FORMAT = 11
"""The number of the record's format. Raise it with any change after which older records cannot be read, or are read
wrongly."""


@dataclass(frozen=True)
class Command:
    """What was typed to run an item, so that the command line can go on with it."""

    folder: str
    """The folder in which it was typed."""
    pipeline: str
    """As `load_pipeline` takes it."""
    settings: str | None = None
    """The settings file, or None if there was none."""
    changes: tuple[str, ...] = ()
    """What `--set` was given. Of two for the same key, there is only the last."""


@dataclass(frozen=True)
class Record:
    path: Path

    def command(self, id: str) -> Command | None:
        """What was typed to run an item, with what later commands changed for it, or None if that was not the command
        line."""
        _refuse_old(self.path)
        told = _read_item(self.path, id)["command"]
        return told and Command(told["folder"], told["pipeline"], told["settings"], tuple(told["changes"]))

    def output_name(self, id: str) -> str:
        """The name of the folder that an item's output gets outside of the record."""
        name = _read_item(self.path, id)["output"]
        if not is_name(name):
            raise MinicombError(f'the output of {id} has the name "{name}", which is not that of one folder')
        return name

    @contextmanager
    def held(self, id: str) -> Iterator[bool]:
        """Keep every command from changing an item during the block, for someone who only reads it. False if one has it
        now."""
        with (self.folder(id) / _EVENTS).open("rb") as file:
            yield _lock(file, fcntl.LOCK_SH)

    def entry(self, id: str) -> Entry:
        """What an item starts from, with the paths that were given, and not those of the copies."""
        return _entry_in(_read_item(self.path, id))

    @property
    def live(self) -> bool:
        """Whether a command works in it now."""
        reader = self.follow()
        reader.look()
        return bool(reader.live or reader.commands)

    def commands(self, *, tidy: bool = False) -> set[str]:
        """The IDs of the commands that are running items here. `tidy` removes what killed ones left."""
        going = set()
        for path in self.path.glob(_RUNNING + "[0-9a-f]" * 32):
            with suppress(FileNotFoundError), path.open("rb") as file:  # It goes when the command ends.
                if not _lock(file, fcntl.LOCK_EX if tidy else fcntl.LOCK_SH):
                    going.add(path.name.removeprefix(_RUNNING))
                # Not one that a command has made again under this name, and nothing of someone else.
                elif tidy and not _size(file) and os.path.samestat(path.stat(), os.fstat(file.fileno())):
                    path.unlink()
        return going

    def follow(self, id: str | None = None) -> Follower:
        """For reading the events of all items, or of one, again and again."""
        return Follower(self, id)

    def events(self, id: str | None = None) -> list[Event]:
        """Every event so far, of all items or of one. Raise `SettingsError` if the record has another format."""
        return self.follow(id).look()

    def state(self, id: str | None = None) -> RunState:
        return fold(self.events(id))

    def item(self, id: str, state: RunState | None = None) -> ItemState:
        """Raise `MinicombError` for an unknown item, naming the known ones. With a `state` of the record, it does not
        read the events again."""
        items = (state or self.state(id)).items
        if id not in items:
            raise MinicombError(f'{self.path} has no item "{id}"; {instead(id, self.ids())}')
        return items[id]

    def ids(self) -> list[str]:
        return sorted(path.parent.name for path in self.path.glob(f"items/*/{_EVENTS}"))

    def folder(self, id: str) -> Path:
        """The folder of an item, with all that belongs to it."""
        return self.path / "items" / id

    def folders(self, id: str) -> dict[str, Path]:
        """Those folders in the folder of an item that are there, by name: its files that came home, in `OUTPUT`,
        `WORKSPACE` and `LAST_ATTEMPT`, and its saved calls, in `CALLS`."""
        places = {name: self.folder(id) / name for name in (OUTPUT, WORKSPACE, LAST_ATTEMPT, CALLS)}
        return {name: folder for name, folder in places.items() if folder.exists()}

    def agrees(self, id: str, item: ItemState) -> bool:
        """Whether `item.json` and the folders say of an item what its events do. A process that is killed between the
        two leaves them apart, and then the events count."""
        has_files = not {OUTPUT, WORKSPACE, LAST_ATTEMPT}.isdisjoint(self.folders(id))
        return ("status" in _read_item(self.path, id)) == bool(item.ended) and (bool(item.ended) or not has_files)

    def versions(self, id: str) -> list[ItemVersion]:
        """Every version of an item's files, in the order they were made, also those of attempts that were rejected."""
        return Parts(id, self.events(id)).versions

    def history(self, id: str) -> Path:
        """The folder of an item's history, for `engine/home.py`."""
        return self.folder(id) / _HISTORY


@dataclass
class _Place:
    """How far the events of an item have been read."""

    at: int = 0
    """After so many bytes."""
    lines: int = 0
    unfinished: Event | None = None
    """The latest event since the item was started, if it has no end yet."""
    died: Event | None = None
    """The end that was added because its process had died, until it is in the file."""

    def read(self, file: BinaryIO, name: Path, *, live: bool, end: int) -> list[Event]:
        """What is new up to the byte `end`. The last line is left out if it is not whole, because a run is writing it,
        or was killed then. An item that is not `live` gets the end that its process could not write, so that its clock
        stands still."""
        file.seek(self.at)
        whole = file.read(end - self.at).rpartition(b"\n")[0]
        events = []
        for line in whole.split(b"\n") if whole else ():
            self.lines += 1
            event = Event(**_from_json(line, f"{name}, line {self.lines},"))
            if event.kind in ("item_started", "item_ended", "item_stopped"):
                self.unfinished = event if event.kind == "item_started" else None
            elif self.unfinished:
                self.unfinished = max(self.unfinished, event, key=lambda each: each.at)  # A clock can be set back.
            if event != self.died:
                events.append(event)
            self.died = None
        self.at += len(whole) + bool(whole)
        if self.unfinished and not live:
            self.died = Event("item_stopped", self.unfinished.at, self.unfinished.item, data={"how": "died"})
            self.unfinished = None
            events.append(self.died)
        return events


class Follower:
    """Reads the events of the items in a record, each time only what is new."""

    def __init__(self, record: Record, only: str | None = None) -> None:
        self.live: set[str] = set()
        """The items that a command had at the last look: those that run, or whose old machine it was stopping."""
        self.commands: set[str] = set()
        """The commands that were going then."""
        self._record = record
        self._only = only
        self._places: dict[str, _Place] = {}

    def look(self) -> list[Event]:
        """What happened since the last look, the events of each item in their order. An item whose process died has an
        `item_stopped`, whether or not that is in the record already."""
        if not self._places:
            _refuse_old(self._record.path)
        self.commands = self._record.commands()  # First, for the same reason as the lock in `_look`.
        new = [self._look(id) for id in self._record.ids() if self._only in (None, id)]
        # Not sorted, because a clock can be set back, and the events of an item have to stay in their order.
        return [*heapq.merge(*new, key=lambda event: event.at)]

    def goes_on(self, state: RunState) -> bool:
        """Whether more is to come for `state`, which has the events up to the last look. A record goes on while a
        command does, and an item while it runs or such a command has it in line."""
        if not self._only:
            return bool(self.live or self.commands)
        # The command may have begun and queued it during the last look.
        going = self.commands | self._record.commands()
        return any(not each.ended and (self.live or each.queued_by in going) for each in state.items.values())

    def _look(self, id: str) -> list[Event]:
        if id not in self._places:
            _read_item(self._record.path, id)
            self._places[id] = _Place()
        path = self._record.folder(id) / _EVENTS
        with path.open("rb") as file:
            # The lock first. Otherwise an item that ends now could end unseen.
            live = not _lock(file, fcntl.LOCK_SH)
            end = _size(file)  # What is written from now on belongs to a process that this look did not see.
            fcntl.flock(file, fcntl.LOCK_UN)
            (self.live.add if live else self.live.discard)(id)
            return self._places[id].read(file, path, live=live, end=end)


def open_record(path: Path) -> Record:
    """Raise `MinicombError` when `path` holds no record, naming those in it or beside it."""
    if is_record(path):
        return Record(path)
    if inside := _records_in(path):
        raise MinicombError(f"{path} is not a record itself; {instead('', inside)}")
    beside = _records_in(path.parent)
    others = f"; {instead('', beside)}" if beside else ""
    raise MinicombError(f"{path} holds no record{nearest(path, map(Path, beside)) or others}")


def is_record(path: Path) -> bool:
    try:
        return (path / _OLD).is_file() or bool(Record(path).ids())
    except PermissionError:  # Before Python 3.14, as for a folder of someone else beside it.
        return False


def _read_item(record: Path, id: str) -> dict[str, Any]:
    """What `item.json` says. Raise `SettingsError` if it has another format than this version writes."""
    path = Record(record).folder(id) / _ITEM
    told = _from_json(path.read_bytes(), path)
    if told["format"] != FORMAT:
        raise _other_format(record, told["version"])
    return told


def _refuse_old(record: Path) -> None:
    """Raise `SettingsError` for a record of a version that wrote one file for the whole run."""
    path = record / _OLD
    if path.is_file():
        told = _from_json(path.read_bytes(), path)
        # The first two versions did not name themselves, and v0.1.0 wrote no command.
        raise _other_format(record, told.get("version", "0.1.1" if "command" in told else "0.1.0"))


def _other_format(record: Path, by: str) -> SettingsError:
    told = f"{record} was written by minicomb {by}, and version {version('minicomb')} cannot read it"
    if ".dev" in by:
        return SettingsError(f"{told}. No release has {by}, so only the commit that wrote it can.")
    source = f"git+https://github.com/listar2000/minicomb@v{by}"
    show = shlex.join(["uvx", "--from", source, "minicomb", "show", str(record)])
    return SettingsError(f"{told}. To look at it with the version that wrote it:\n\n  {show}")


def _records_in(folder: Path) -> list[str]:
    return [str(path) for path in sorted(folder.iterdir()) if is_record(path)] if folder.is_dir() else []


type KeptSession = tuple[str, Sequence[Mapping[str, Any]]]
"""An agent's name, and the entries of its session."""


class OwnPath(NamedTuple):
    """A path below the folder of an item, which can be moved."""

    name: str
    """As seen from that folder."""
    is_resolved: bool
    """Whether it was spelled with the real place of the folder, and not with the one that the command line gave."""
    was_there: bool
    """Whether it led to something. If not, a later run does not need it to."""


class ItemWriter:
    """One item's folder in the record. Nothing is written there but between `take` and `close`. What it needs of the
    folder is named from there, so that the folder can be moved."""

    def __init__(self, record: RecordWriter, id: str) -> None:
        self.id = id
        self._record = record
        self._folder = Record(record.path).folder(id)
        self.history = self._folder / _HISTORY
        """What the history of the item keeps on this computer. Nothing else looks into it."""
        self._asked: dict[str, Any] = {}
        """What `item.json` says of what was asked for, from `take` on."""
        self._numbers = itertools.count(1)
        self._events: BinaryIO | None = None

    def take(self) -> bool:
        """Keep every other command from the item until `close`, or until this process ends. Read its state again, and
        repair what a killed process left half done. Return False if another command has it. Raise `SettingsError` if
        its folder cannot be written."""
        path = self._folder / _EVENTS
        try:
            self._events = path.open("ab+", buffering=0)
        except OSError as error:
            raise SettingsError(f"{path.parent} cannot be written: {error.strerror}") from error
        # Whoever reads the events takes the lock for a moment, so one refusal does not mean that a run has it.
        if not any(_lock(self._events, fcntl.LOCK_EX) or time.sleep(0.02) for _ in range(3)):
            self.close()
            return False
        place = _Place()
        events = place.read(self._events, path, live=False, end=_size(self._events))
        self._events.truncate(place.at)  # A crash may have cut the last line short.
        if place.died:
            self.write(place.died)
        self._record.state.items |= fold(events).items
        item, record = self._record.state.items[self.id], Record(self._record.path)
        told = _read_item(record.path, self.id)
        self._asked = {name: told[name] for name in _ASKED}
        if not record.agrees(self.id, item):
            if item.ended and item.ended_at:
                _write_json(self._folder / _ITEM, self._asked | self._outcome(item.ended, item.ended_at))
            else:
                self.clear()
        return True

    def write(self, event: Event) -> Event:
        """Write an event, and return it without keys."""
        assert self._events
        event = replace(event, data=self._record.secrets.clean(event.data))
        line = _to_bytes(vars(event)) + b"\n"
        end = _size(self._events)
        try:
            while line:  # A disk that is nearly full takes a part of it, and then raises.
                line = line[self._events.write(line) :]
        except OSError:
            self._events.truncate(end)  # So that the next event starts on a new line.
            raise
        return event

    def close(self) -> None:
        """Let others take it."""
        if self._events:
            self._events.close()

    @property
    def kept(self) -> Kept:
        """What its events say that a later run needs."""
        return self._record.state.items[self.id].kept

    @property
    def entry(self) -> Entry:
        """What it starts from, with the path of the copy. Raise `MinicombError` when the copy is gone, because the item
        would begin with nothing and pay for all its calls again."""
        entry = _with_copy(_entry_in(self._asked), self._folder)
        if entry.path and not (entry.path.is_file() if entry.file else entry.path.is_dir()):
            raise MinicombError(f"{entry.path} is gone, and the item starts from it")
        return entry

    def ask(self, asked: Mapping[str, Any]) -> None:
        """Change what is asked for. Until `clear`, only the command gets into `item.json`, where a later one looks for
        it. The rest still tells how the old output was made."""
        self._asked |= asked
        told = _read_item(self._record.path, self.id)
        _write_json(self._folder / _ITEM, told | {"command": self._asked["command"]})

    def clear(self) -> None:
        """Delete what an earlier end of the item left, also in `item.json`."""
        _write_json(self._folder / _ITEM, self._asked)
        for name in (OUTPUT, WORKSPACE, LAST_ATTEMPT):
            shutil.rmtree(self._folder / name, ignore_errors=True)

    # Its saved calls

    def start(self) -> None:
        """Begin with the calls that were saved so far. The files of others are deleted."""
        calls = self.kept.calls
        (self._folder / CALLS).mkdir(parents=True, exist_ok=True)
        for name in (OUTPUT, WORKSPACE, LAST_ATTEMPT):
            shutil.rmtree(self._folder / f".new-{name}", ignore_errors=True)
        for folder in self._folder.glob(f"{CALLS}/*"):
            if folder.name not in calls:
                shutil.rmtree(folder, ignore_errors=True)
        self._numbers = itertools.count(1 + max(map(_number, calls), default=0))

    def new_call(self, name: str) -> str:
        """What `SavedCall.folder` says of a new one."""
        return f"{next(self._numbers):04}-{_file_name(name)}"

    def write_sessions(self, call: str, messages: Sequence[Message], sessions: Sequence[KeptSession]) -> None:
        """Keep what the agents of a call wrote, for people to read, in place of what was kept of it before."""
        if not messages and not sessions:
            return
        clean, calls = self._record.secrets.clean, self._folder / CALLS
        new = calls / f".new-{call}"
        new.mkdir()
        if messages:
            (new / "messages.json").write_bytes(_to_bytes(clean([asdict(message) for message in messages])))
        for n, (agent, entries) in enumerate(sessions, start=1):
            path = new / "sessions" / f"{n:02}-{_file_name(agent)}.jsonl"
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"".join(_to_bytes(clean(entry)) + b"\n" for entry in entries))
        shutil.rmtree(calls / call, ignore_errors=True)
        new.rename(calls / call)

    # Its files

    def new_folder(self, name: str) -> Path:
        """An empty folder for `end` to put in its place. `name` is `OUTPUT`, `WORKSPACE` or `LAST_ATTEMPT`."""
        new = self._folder / f".new-{name}"
        new.mkdir()
        return new

    def end(self, ended: Mapping[str, Any], at: float) -> None:
        """Put every `new_folder` in its place. Write the data of `item_ended`, which happens `at` that time, with when
        the item ran and what it cost in all, where a person finds them."""
        for name in (OUTPUT, WORKSPACE, LAST_ATTEMPT):
            new = self._folder / f".new-{name}"
            if new.exists() and (name == OUTPUT) == (ended["status"] == "done"):
                new.rename(self._folder / name)
        _write_json(self._folder / _ITEM, self._asked | self._outcome(ended, at))

    def _outcome(self, ended: Mapping[str, Any], at: float) -> dict[str, Any]:
        item = self._record.state.items[self.id]
        spent = {
            "ran": [{"from": round(start, 6), "to": round(end, 6)} for start, end in item.ran(at)],
            "seconds": round(item.seconds(at), 6),
            "cost": round(item.cost_usd, 6),
            "some_cost_unknown": item.some_cost_unknown,
            "some_cost_estimated": item.some_cost_estimated,
        }
        return self._record.secrets.clean({**ended, **spent})

    def new_folder_in(self, group: str, name: str) -> Path:
        """An empty folder in `group`, a folder of the item, named after `name`, where no service wrote before."""
        for number in itertools.count(1):
            path = f"{group}/{_file_name(name)}-{number}"
            if path in self.kept.service_folders:
                continue
            folder = self._folder / path
            with suppress(FileExistsError):
                folder.mkdir(parents=True)
                return folder
        raise AssertionError("the numbers never end")

    def path_of(self, folder: Path) -> str | None:
        """Where in the item's folder another one is, or None if it is not there."""
        path, own = folder.resolve(), self._folder.resolve()
        return path.relative_to(own).as_posix() if path.is_relative_to(own) else None

    def folder_at(self, path: str) -> Path:
        """The folder for what `path_of` gave. Raise `LookupError` when it is gone or cannot be read."""
        folder = self._folder / path
        try:
            os.listdir(folder)
        except (FileNotFoundError, NotADirectoryError, PermissionError) as error:
            raise LookupError(f"{folder} is gone or cannot be read") from error
        return folder

    def own_path(self, path: Path) -> OwnPath | None:
        """What to call a path below the item's folder, or None for any other. Only the spelling counts, because a step
        can tell a link from what it leads to."""
        for own, is_resolved in ((self._folder, False), (self._folder.resolve(), True)):
            if path.is_relative_to(own):
                name = path.relative_to(own).as_posix()
                leads_out = os.path.normpath(name).split("/")[0] == ".."
                return None if leads_out else OwnPath(name, is_resolved, os.path.lexists(path))
        return None

    def path_at(self, own: OwnPath, *, must_exist: bool) -> Path:
        """The path for what `own_path` gave. With `must_exist`, raise `LookupError` when what was there is gone."""
        path = (self._folder.resolve() if own.is_resolved else self._folder) / own.name
        if must_exist and own.was_there and not os.path.lexists(path):
            raise LookupError(f"{path} is gone")
        return path


class RecordWriter:
    """What one command writes into a record."""

    def __init__(self, path: Path, secrets: Secrets, state: RunState) -> None:
        self.path = path.absolute()  # A step may change the current folder.
        self.secrets = secrets
        self.state = state
        """That of the record before this command, and of each item that it took since then."""
        self.id = uuid4().hex
        self._items: dict[str, ItemWriter] = {}
        self._going: BinaryIO | None = None

    def begin(self) -> None:
        """Let others see until `close` that this command is going, also between two of its items."""
        path = self.path / f"{_RUNNING}{self.id}"
        # Before it is locked, another command may remove it, as one that a killed command left.
        while not self._going or not os.fstat(self._going.fileno()).st_nlink:
            self._going = path.open("wb")
            fcntl.flock(self._going, fcntl.LOCK_EX)  # A reader has it for a moment at most.

    def add(self, event: Event) -> Event:
        """Update `state`, and write the event if it is about an item. Return it without keys."""
        if event.item:
            event = self.item(event.item).write(event)
        self.state.apply(event)
        return event

    def item(self, id: str) -> ItemWriter:
        """Always the same one for an item."""
        if id not in self._items:
            self._items[id] = ItemWriter(self, id)
        return self._items[id]

    def mend(self) -> None:
        """Repair the items whose files say something else than their events, unless another command has them.
        Remove what killed commands left."""
        Record(self.path).commands(tidy=True)
        for id, item in [*self.state.items.items()]:
            if not Record(self.path).agrees(id, item) and self.item(id).take():
                self.item(id).close()

    def close(self) -> None:
        for item in self._items.values():
            item.close()
        if self._going:
            (self.path / f"{_RUNNING}{self.id}").unlink(missing_ok=True)
            self._going.close()


OUTPUT, WORKSPACE, LAST_ATTEMPT, CALLS = "output", "workspace", "last-attempt", "calls"
"""The folders of an item: three in which its files come home, and one with its saved calls."""

_INPUT, _HISTORY, _EVENTS, _ITEM = "input", "history", "events.jsonl", "item.json"
_ASKED = ("format", "version", "pipeline", "command", "settings", "input", "output")
"""What `item.json` says of an item before it starts, and after its end too."""
_UNFINISHED, _INPUT_FILE = ".items", "input.json"
"""The folder of the items of a new run, until all of them are there, and the input file that would make them again."""
_RUNNING = ".running-"
"""Begins the name of the file on which a command holds a lock while it goes on. Its ID follows."""
_OLD = "run.json"
"""Up to format 8, a record had this file, and one list of events for all items."""


def _lock(file: BinaryIO, kind: int) -> bool:
    """Lock an open file, unless another process, or this one, has it. The lock ends when the file is closed."""
    try:
        fcntl.flock(file, kind | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _size(file: BinaryIO) -> int:
    return os.fstat(file.fileno()).st_size


def check_unused(path: Path) -> None:
    """Raise `SettingsError` unless a new record can go there: nothing, or an empty folder."""
    if is_record(path):
        resume = shlex.join(["minicomb", "resume", str(path)])
        raise SettingsError(f"{path} has a run already. To go on with it:\n\n  {resume}")
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        begun = ", and another command is starting a run in it, or was killed when it did"
        why = begun if (path / _UNFINISHED).is_dir() else " and holds no record"
        raise SettingsError(f"{path} is not empty{why}; choose another --out")


@contextmanager
def new_items(path: Path) -> Iterator[Path]:
    """A folder in which to `make_item` for every item of a new record, and to `write_input_file`. At the end of the
    block, all of it appears in the record at once, and without an end nothing is left. A process that is killed leaves
    the unfinished folder, and nobody deletes it, because it could be someone's own. Raise `SettingsError` as
    `check_unused`."""
    check_unused(path)
    was_there = path.exists()
    path.mkdir(parents=True, exist_ok=True)
    # The dot folder is in the record and not beside it, because the record may be on a disk of its own.
    new = path / _UNFINISHED
    try:
        new.mkdir()
    except FileExistsError:
        check_unused(path)
        raise
    try:
        if (path / "items").exists():  # Another command was faster.
            check_unused(path)
        yield new
        (new / f".{_INPUT_FILE}").rename(path / _INPUT_FILE)
        try:
            new.rename(path / "items")
        except BaseException:  # Any earlier, an `input.json` there would be that of another command.
            (path / _INPUT_FILE).unlink()
            raise
    except BaseException:
        shutil.rmtree(new, ignore_errors=True)
        if not was_there:
            with suppress(OSError):  # Something else may be in it by now.
                path.rmdir()
        raise


def make_item(folder: Path, entry: Entry, asked: Mapping[str, Any], secrets: Secrets) -> Event:
    """Make the folder of a new item, with a copy of its file or folder and what was `asked` for, as `asked_for` gives
    it. Neither has keys, as the item's history would have none. Return the first event of that history. Raise
    `SettingsError` when its input is gone."""
    folder.mkdir()
    if to := _with_copy(entry, folder).path:
        assert entry.path
        if not entry.path.exists():
            raise SettingsError(secrets.clean(f"{entry.path} is gone, so the record cannot get a copy of it"))
        with aside() as copy:  # A process that is killed leaves no key in the record.
            if entry.folder:
                copy_folder(entry.folder, copy)
            else:
                shutil.copy2(entry.path, copy / to.name)
            secrets.clean_files(copy)
            copy_folder(copy, folder / _INPUT)
    given = secrets.clean(entry.as_json())
    output = given.pop("output", folder.name)
    _write_json(folder / _ITEM, {**asked, "input": given, "output": output})
    data = {"by": "", "pipeline": asked["pipeline"], "rejected": False, "redo": []}
    queued = Event("item_queued", time.time(), folder.name, data=data)
    (folder / _EVENTS).write_bytes(_to_bytes(vars(queued)) + b"\n")
    return queued


def write_input_file(new: Path, entries: Mapping[str, Entry], secrets: Secrets) -> None:
    """Write the input file of a run whose items are in `new`, the folder of `new_items`. It leads to their copies, so a
    new run can start from it."""
    # With every output, because a new run would give those without one other names.
    copies = [replace(_with_copy(entry, Path("items", id)), output=entry.output or id) for id, entry in entries.items()]
    _write_json(new / f".{_INPUT_FILE}", secrets.clean(input_file(copies)))


def _with_copy(entry: Entry, folder: Path) -> Entry:
    """`entry` with the path of the copy, which is in the folder of its item."""
    copy = folder / _INPUT
    return replace(entry, file=entry.file and copy / entry.file.name, folder=entry.folder and copy)


def _entry_in(told: Mapping[str, Any]) -> Entry:
    """What `item.json` says of the input."""
    return Entry.of(told["input"])


def asked_for(pipeline: str, settings: Settings, command: Command | None, secrets: Secrets) -> dict[str, Any]:
    """What `item.json` says of how an item runs, without keys."""
    about = {"pipeline": pipeline, "command": readable(command), "settings": readable(settings)}
    return {"format": FORMAT, "version": version("minicomb"), **secrets.clean(about)}


def _file_name(name: str) -> str:
    return re.sub(r"[^\w.-]", "_", name)


def _number(name: str) -> int:
    return int(name.partition("-")[0])


def _to_bytes(value: Any) -> bytes:
    # A file name that is not UTF-8 has characters that cannot be encoded. As JSON escapes, they survive.
    return json.dumps(value, ensure_ascii=False).encode(errors="backslashreplace")


def _from_json(content: bytes, name: object) -> Any:
    try:
        return json.loads(content)
    except ValueError as error:  # A run that is killed leaves no such thing.
        raise MinicombError(f"{name} is damaged ({error}); if the record was copied, copy it again") from error


def _write_json(path: Path, value: Any) -> None:
    new = path.with_name(f".new-{path.name}")
    new.write_bytes(_to_bytes(value))
    new.replace(path)


def readable(value: Any, files: Callable[[Version], Any] = str) -> Any:
    """`value` as JSON for people: a dataclass as an object, a check by its name, and a version as `files` says."""
    if isinstance(value, Version):
        return files(value)
    if isinstance(value, Mapping):
        return {str(name): readable(each, files) for name, each in value.items()}
    if isinstance(value, list | tuple):
        return [readable(each, files) for each in value]
    if hasattr(value, "judge"):
        return str(value.name)
    if is_dataclass(value):
        return {each.name: readable(getattr(value, each.name), files) for each in fields(value)}
    return value if value is None or isinstance(value, bool | int | float | str) else str(value)
