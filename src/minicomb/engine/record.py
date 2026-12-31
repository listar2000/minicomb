"""The record: the folder that holds everything a run did. See docs/record.md.

`open_record` reads one, also while a run writes it. `RecordWriter` is for `runner` and `context`. What it writes is
either there as a whole or not at all, because it gets its name last. A name that starts with a dot is unfinished work
or waste.
"""

from __future__ import annotations

import fcntl
import itertools
import json
import os
import re
import shlex
import shutil
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass, fields, is_dataclass, replace
from importlib.metadata import version
from pathlib import Path
from typing import Any, BinaryIO

from minicomb.engine.events import Event, ItemState, RunState, fold
from minicomb.engine.kept import Kept, SavedCall
from minicomb.engine.parts import ItemVersion, Parts
from minicomb.engine.secrets import Secrets
from minicomb.errors import MinicombError, SettingsError, instead, nearest
from minicomb.protocols import Message
from minicomb.settings import Settings
from minicomb.workspace import Version

FORMAT = 6
"""The number of the record's format. Raise it with any change after which older records cannot be read, or are read
wrongly."""


@dataclass(frozen=True)
class Command:
    """How a run was started, so that the command line can show how to go on with it."""

    folder: str
    """The folder in which it was typed."""
    arguments: tuple[str, ...]
    """What stood after `minicomb`, except for the record and what holds for one run only, such as `--redo`."""


@dataclass(frozen=True)
class Record:
    path: Path

    @property
    def command(self) -> Command | None:
        """What started its last run, or None if that was not the command line."""
        told = _read_run(self.path)["command"]
        return Command(told["folder"], tuple(told["arguments"])) if told else None

    @property
    def live(self) -> bool:
        """Whether a process is running it now. A record that is neither live nor ended belongs to a run that died, or
        no run has begun in it."""
        path = self.path / "events.jsonl"
        if not path.exists():
            return False
        with path.open("rb") as events:
            return not _lock(events, fcntl.LOCK_SH)

    def events(self) -> list[Event]:
        """Every event so far. The last line is left out if it is not whole, because a run is writing it, or was killed
        then. Raise `SettingsError` if the record has another format."""
        if is_record(self.path):
            _read_run(self.path)
        path = self.path / "events.jsonl"
        *lines, _ = path.read_bytes().split(b"\n") if path.exists() else [b""]
        return [Event(**_from_json(line, f"{path}, line {number},")) for number, line in enumerate(lines, start=1)]

    def state(self) -> RunState:
        return fold(self.events())

    def item(self, id: str, state: RunState | None = None) -> ItemState:
        """Raise `MinicombError` for an unknown item, naming the known ones. With the `state` of the record, it does not
        read all events again."""
        items = (state or self.state()).items
        if id not in items:
            raise MinicombError(f'{self.path} has no item "{id}"; {instead(id, items)}')
        return items[id]

    def folders(self, id: str) -> dict[str, Path]:
        """Those folders of an item that are there: its files that came home, by `RESULTS`, `WORKSPACE` and
        `LAST_ATTEMPT`, and by `CALLS`, its saved calls."""
        own = self.path / "items" / id
        places = {
            RESULTS: self.path / "results" / id,
            **{name: own / name for name in (WORKSPACE, LAST_ATTEMPT, CALLS)},
        }
        return {name: folder for name, folder in places.items() if folder.exists()}

    def versions(self, id: str) -> list[ItemVersion]:
        """Every version of an item's files, in the order they were made, also those of attempts that were rejected."""
        return Parts(id, self.events()).versions

    def history(self, id: str) -> Path:
        """The folder of an item's history, for `engine/home.py`."""
        return self.path / "items" / id / _HISTORY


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
        return (path / "run.json").is_file()
    except PermissionError:  # Before Python 3.14, as for a folder of someone else beside it.
        return False


def _read_run(record: Path) -> dict[str, Any]:
    """What `run.json` says. Raise `SettingsError` if the record has another format than this version writes."""
    run = _from_json((record / "run.json").read_bytes(), record / "run.json")
    # The first two versions wrote neither of the two, and v0.1.0 no command.
    run = ({"format": 1, "version": "0.1.1"} if "command" in run else {"format": 0, "version": "0.1.0"}) | run
    if run["format"] != FORMAT:
        by = run["version"]
        told = f"{record} was written by minicomb {by}, and version {version('minicomb')} cannot read it"
        if ".dev" in by:
            raise SettingsError(f"{told}. No release has {by}, so only the commit that wrote it can.")
        source = f"git+https://github.com/listar2000/minicomb@v{by}"
        show = shlex.join(["uvx", "--from", source, "minicomb", "show", str(record)])
        raise SettingsError(f"{told}. To look at it with the version that wrote it:\n\n  {show}")
    return run


def _records_in(folder: Path) -> list[str]:
    return [str(path) for path in sorted(folder.iterdir()) if is_record(path)] if folder.is_dir() else []


type KeptSession = tuple[str, Sequence[Mapping[str, Any]]]
"""An agent's name, and the entries of its session."""


class ItemWriter:
    """One item's folder in the record, while a run writes it."""

    def __init__(self, record: RecordWriter, id: str) -> None:
        self.id = id
        self._record = record
        self._folder = record.path / "items" / id
        self.history = self._folder / _HISTORY
        """What the history of the item keeps on this computer. Nothing else looks into it."""
        self._results = record.path / "results" / id
        self._keys: set[str] = set()
        """Those of the calls that the item has come to since it started."""
        self._numbers = itertools.count(1)

    @property
    def kept(self) -> Kept:
        """What its events say that a later run needs."""
        return self._record.state.items[self.id].kept

    def clear(self) -> None:
        """Delete what an earlier end of the item left."""
        (self._folder / "outcome.json").unlink(missing_ok=True)
        for folder in (self._results, self._folder / WORKSPACE, self._folder / LAST_ATTEMPT):
            shutil.rmtree(folder, ignore_errors=True)

    # Its saved calls

    def start(self) -> None:
        """Begin with the calls that were saved so far. The files of others are deleted."""
        calls = self.kept.calls
        (self._folder / CALLS).mkdir(parents=True, exist_ok=True)
        for name in (RESULTS, WORKSPACE, LAST_ATTEMPT):
            shutil.rmtree(self._folder / f".new-{name}", ignore_errors=True)
        for folder in self._folder.glob(f"{CALLS}/*"):
            if folder.name not in calls:
                shutil.rmtree(folder, ignore_errors=True)
        self._keys.clear()
        self._numbers = itertools.count(1 + max(map(_number, calls), default=0))

    def claim(self, alike: str, place: str, holds: Callable[[SavedCall], bool]) -> tuple[str, SavedCall | None]:
        """The `SavedCall.key` for a call with this hash at `place`, and the saved call to use for it, if there is one
        for which `holds` is true. Equal calls may come in any order. No two get the same key, which also names their
        sessions, so each goes on with all that one of them had, and three equal calls stay three."""
        saved = [
            call
            for call in self.kept.calls.values()
            if call.key.startswith(f"{alike}-") and call.key not in self._keys and holds(call)
        ]
        # Each should get its own result again.
        chosen = min(saved, key=lambda call: (call.place != place, call.outcome == "cut off"), default=None)
        numbered = (f"{alike}-{number}" for number in itertools.count(1))
        key = chosen.key if chosen else next(key for key in numbered if key not in self._keys)
        self._keys.add(key)
        return key, chosen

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
        """An empty folder for `end` to put in its place. `name` is `RESULTS`, `WORKSPACE` or `LAST_ATTEMPT`."""
        new = self._folder / f".new-{name}"
        new.mkdir()
        return new

    def end(self, ended: Mapping[str, Any]) -> None:
        """Put every `new_folder` in its place, and write the data of `item_ended` where a person finds them."""
        self._folder.mkdir(parents=True, exist_ok=True)
        for name in (RESULTS, WORKSPACE, LAST_ATTEMPT):
            new, place = self._folder / f".new-{name}", self._results if name == RESULTS else self._folder / name
            if new.exists() and (name == RESULTS) == (ended["status"] == "done"):
                place.parent.mkdir(exist_ok=True)
                new.rename(place)
        _write_json(self._folder / "outcome.json", self._record.secrets.clean(ended))

    def new_shared_folder(self, group: str, name: str) -> Path:
        """An empty folder in the folder `group` of the record, named after the item and `name`."""
        for number in itertools.count(1):
            folder = self._folder.parents[1] / group / f"{_file_name(self.id)}-{_file_name(name)}-{number}"
            with suppress(FileExistsError):
                folder.mkdir(parents=True)
                return folder
        raise AssertionError("the numbers never end")

    def path_of(self, folder: Path) -> str | None:
        """Where in the record a folder is, or None if it is not there."""
        path, record = folder.resolve(), self._folder.parents[1].resolve()
        return path.relative_to(record).as_posix() if path.is_relative_to(record) else None

    def folder_at(self, path: str) -> Path:
        """The folder for what `path_of` gave. Raise `LookupError` when it is gone or cannot be read."""
        folder = self._folder.parents[1] / path
        try:
            os.listdir(folder)
        except (FileNotFoundError, NotADirectoryError, PermissionError) as error:
            raise LookupError(f"{folder} is gone or cannot be read") from error
        return folder


class RecordWriter:
    """The record while a run writes it. No other run can use it until `close`, or until this process ends."""

    def __init__(self, path: Path, secrets: Secrets) -> None:
        self.path = path
        self.secrets = secrets
        self.state = RunState()
        self._events: BinaryIO | None = None
        self._items: dict[str, ItemWriter] = {}

    def check(self, pipeline: str) -> None:
        """Raise `SettingsError` if `open` would."""
        self._check_content(pipeline)
        if Record(self.path).live:
            raise self._in_use()

    def _in_use(self) -> SettingsError:
        watch = shlex.join(["minicomb", "watch", str(self.path)])
        return SettingsError(f"{self.path} is in use by another run. To follow that one:\n\n  {watch}")

    def _check_content(self, pipeline: str) -> None:
        if is_record(self.path):
            other = _read_run(self.path)["pipeline"]
            if other != pipeline:
                raise SettingsError(f"{self.path} is a record of {other}, not of {pipeline}; choose another --out")
        elif self.path.exists() and not (self.path.is_dir() and _is_unused(self.path)):
            raise SettingsError(f"{self.path} is not empty and holds no record; choose another --out")

    def open(self, pipeline: str) -> None:
        """Take the record for a run of `pipeline`, and make it if there is none. Raise `SettingsError` if it is in use
        or holds something else."""
        self._check_content(pipeline)
        try:
            self.path.mkdir(parents=True, exist_ok=True)
            self._events = (self.path / "events.jsonl").open("ab", buffering=0)
        except OSError as error:
            raise SettingsError(f"{self.path} cannot be written: {error.strerror}") from error
        # Reading `Record.live` takes the lock for a moment, so one refusal does not mean that a run has it.
        if not any(_lock(self._events, fcntl.LOCK_EX) or time.sleep(0.02) for _ in range(3)):
            raise self._in_use()
        content = (self.path / "events.jsonl").read_bytes()
        self._events.truncate(content.rfind(b"\n") + 1)  # A crash may have cut the last line short.
        self.state = Record(self.path).state()
        self.path = self.path.absolute()  # A step may change the current folder. The errors above name it as typed.

    def describe(self, pipeline: str, settings: Settings, items: Collection[str], command: Command | None) -> None:
        known = sorted({*self.state.items, *items})
        described = {
            "format": FORMAT,
            "version": version("minicomb"),
            "pipeline": pipeline,
            "command": readable(command),
            "settings": readable(settings),
            "items": known,
        }
        _write_json(self.path / "run.json", self.secrets.clean(described))

    def add(self, event: Event) -> Event:
        """Write an event and update `state`. Return the event without keys."""
        assert self._events
        event = replace(event, data=self.secrets.clean(event.data))
        line = _to_bytes(vars(event)) + b"\n"
        end = os.fstat(self._events.fileno()).st_size
        try:
            while line:  # A disk that is nearly full takes a part of it, and then raises.
                line = line[self._events.write(line) :]
        except OSError:
            self._events.truncate(end)  # So that the next event starts on a new line.
            raise
        self.state.apply(event)
        return event

    def item(self, id: str) -> ItemWriter:
        """Always the same one for an item."""
        if id not in self._items:
            self._items[id] = ItemWriter(self, id)
        return self._items[id]

    def close(self) -> None:
        if self._events:
            self._events.close()


RESULTS, WORKSPACE, LAST_ATTEMPT, CALLS = "results", "workspace", "last-attempt", "calls"
"""The folders of an item: three in which its files come home, and one with its saved calls."""

_HISTORY = "history"


def _lock(file: BinaryIO, kind: int) -> bool:
    """Lock an open file, unless another process, or this one, has it. The lock ends when the file is closed."""
    try:
        fcntl.flock(file, kind | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _is_unused(folder: Path) -> bool:
    """Whether a new record can go there. A run that died before it had written `run.json` leaves these two."""
    return {*os.listdir(folder)} <= {"events.jsonl", ".new-run.json"}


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
