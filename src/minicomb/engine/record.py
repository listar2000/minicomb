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
from dataclasses import asdict, dataclass, field, fields, is_dataclass, replace
from importlib.metadata import version
from pathlib import Path
from typing import Any, BinaryIO, Literal, NamedTuple

from minicomb.engine.events import Event, RunState, Status, fold
from minicomb.engine.history import CommitId
from minicomb.engine.parts import ItemVersion, Parts
from minicomb.engine.secrets import Secrets
from minicomb.errors import MinicombError, SettingsError, instead, nearest
from minicomb.protocols import Message
from minicomb.settings import Settings
from minicomb.workspace import Version

FORMAT = 2
"""The number of the record's format. Raise it with any change after which older records cannot be read, or are read
wrongly."""


@dataclass(frozen=True)
class CallRecord:
    """One saved call of an item."""

    name: str
    """What was called: a step's name, `<agent>.work`, `verify` or `solve`."""
    step: str
    outcome: Literal["done", "rejected"]
    problems: tuple[str, ...]
    messages: tuple[Message, ...]
    """The chat, for a call that had one."""
    sessions: tuple[Path, ...] = ()
    """A file for each chat with an agent whose harness gives its session."""
    version: CommitId | None = None
    """The ID of the files that it left, or None if it changed none."""


@dataclass(frozen=True)
class ItemRecord:
    id: str
    status: Status
    reason: str | None
    problems: tuple[str, ...]
    value: Any
    """What the pipeline returned."""
    results: Path | None
    """The folder with what the pipeline delivered, for an item that is done."""
    workspace: Path | None
    """The folder with the files that the pipeline had when the item was rejected or failed."""
    last_attempt: Path | None
    """The folder with the last attempt of the loop that ended a rejected item."""
    calls: Sequence[CallRecord]
    """In the order they finished."""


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
        """Every event so far. A line that a crash or a full disk cut short is left out. Raise `SettingsError` if the
        record has another format."""
        if is_record(self.path):
            _read_run(self.path)
        path = self.path / "events.jsonl"
        events = []
        for line in path.read_bytes().splitlines() if path.exists() else []:
            with suppress(ValueError):
                events.append(Event(**json.loads(line)))
        return events

    def state(self) -> RunState:
        return fold(self.events())

    def value(self, id: str) -> Any:
        """What the pipeline returned for an item. It reads nothing else, so it is quick for many items."""
        return (_outcome(self.path / "items" / id) or {"value": None})["value"]

    def item(self, id: str, state: RunState | None = None) -> ItemRecord:
        """Raise `MinicombError` for an unknown item, naming the known ones. With the `state` of the record, it does not
        read all events again."""
        items = (state or self.state()).items
        if id not in items:
            raise MinicombError(f'{self.path} has no item "{id}"; {instead(id, items)}')
        folder, folders = self.path / "items" / id, self.folders(id)
        ended = _outcome(folder) or {"problems": [], "value": None}
        return ItemRecord(
            id=id,
            status=items[id].status,
            reason=items[id].reason,
            problems=tuple(ended["problems"]),
            value=ended["value"],
            results=folders.get(RESULTS),
            workspace=folders.get(WORKSPACE),
            last_attempt=folders.get(LAST_ATTEMPT),
            calls=[call.as_record() for call in _saved_calls(folder) if call.outcome != "cut off"],
        )

    def folders(self, id: str) -> dict[str, Path]:
        """Those folders of an item that are there: its files that came home, by `RESULTS`, `WORKSPACE` and
        `LAST_ATTEMPT`, and by `CALLS`, its saved calls."""
        own = self.path / "items" / id
        places = {
            RESULTS: self.path / "results" / id,
            **{name: own / name for name in (WORKSPACE, LAST_ATTEMPT, CALLS)},
        }
        return {name: folder for name, folder in places.items() if folder.exists()}

    def saved_calls(self, id: str) -> list[SavedCall]:
        """The saved calls of an item, also those that were cut off and can go on."""
        return _saved_calls(self.path / "items" / id)

    def versions(self, id: str) -> list[ItemVersion]:
        """Every version of an item's files, in the order they were made, also those of attempts that were rejected."""
        return Parts(id, self.events()).versions

    def history(self, id: str) -> Path:
        """The folder with those commits of an item that are on this computer, for `engine/plain.py`."""
        return self.path / "items" / id / _HISTORY

    def save(self, id: str) -> Save | None:
        """The last save of an item's history, or None if it has none, as when its history lies in the record."""
        return _kept(self.path / "items" / id).save

    def expired(self, id: str, now: float) -> int:
        """How many finished calls and turns of an item have to be made again, because its last save has expired."""
        save, calls = self.save(id), self.saved_calls(id)
        if save is None or now < save.until:
            return 0
        return sum(call.worth for call in calls) - sum(left.worth for call in calls if (left := call.left_with(())))

    def machines(self) -> dict[str, dict[str, Machine]]:
        """The sandboxes of each item that nobody has stopped, as far as minicomb knows, by their ID."""
        folders = sorted(self.path.glob(f"items/*/{_MACHINE}"))
        kept = {folder.parent.name: _kept(folder.parent).machines for folder in folders}
        return {id: machines for id, machines in kept.items() if machines}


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
    run = _read_json(record / "run.json")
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


class Turn(NamedTuple):
    """What a turn of a loop left."""

    base: CommitId
    """Where the loop began."""
    commit: CommitId
    attempts: int
    """The attempts used by then."""
    text: str
    """The last message of its agent."""


@dataclass(frozen=True)
class SavedCall:
    """A call in the record: one that finished, or one that was cut off and can go on.

    Its folder holds `call.json`, with the fields below, `chat.json` for a call that had one, and `sessions/` with a
    file for each agent whose harness gives its session. The files are in the history of the item.
    """

    name: str
    step: str
    place: str
    """Where it was in the item, such as `field_guide/draft#2/writer.work`."""
    key: str
    """A hash of its name, its arguments and the files that it could see."""
    uses: Mapping[str, str | None]
    """What it used in the settings, such as `agent.writer`, and a hash of the values that count."""
    outcome: Literal["done", "rejected", "cut off"]
    until_again: bool = False
    """Whether `--again rejected` makes it again."""
    base: CommitId | None = None
    end: CommitId | None = None
    """What it changed lies between these two. Both are None if it changed nothing. Of what a call left that raised a
    `Reject`, only the pipeline's own step has them, for the files of the item."""
    versions: Sequence[CommitId] = ()
    """The commits that `result` names."""
    turns: Sequence[Turn] = ()
    """Those of a loop, so that it can go on after one of them."""
    steps: Sequence[str] = ()
    """The names of the steps that ran in it, such as in a check, and that have no saved call of their own."""
    problems: Sequence[str] = ()
    rejection: str | None = None
    """The class of the `Reject`. `result` then holds its attributes."""
    result: Any = None
    """The value, as `codec` encodes it."""
    replaces: str | None = None
    """The folder of the call that this one took the place of. A crash may have left it there."""
    folder: Path = Path()

    def commits(self) -> set[CommitId]:
        """All commits that it could need."""
        return {*self._needed(), *(commit for turn in self.turns for commit in turn[:2])}

    def _needed(self) -> set[CommitId]:
        return {*self.versions, *filter(None, (self.base, self.end))}

    def left_with(self, there: Collection[CommitId]) -> SavedCall | None:
        """What can be reused of it if only the commits in `there` are left: all of it, or a loop that goes on after an
        earlier turn, or None."""
        turns = [turn for turn in self.turns if turn.base in there and turn.commit in there]
        if self.outcome != "cut off" and self._needed() <= {*there}:
            return replace(self, turns=turns)
        return self.cut_off(turns) if turns else None

    def cut_off(self, turns: Sequence[Turn]) -> SavedCall:
        """The same loop, as if it had been cut off after the last of `turns`."""
        nothing: Any = {"base": None, "end": None, "versions": (), "problems": (), "rejection": None, "result": None}
        return replace(self, outcome="cut off", until_again=False, turns=turns, **nothing)

    @property
    def worth(self) -> int:
        """How many finished calls and turns it saves an item that goes on."""
        return (self.outcome != "cut off") + len(self.turns)

    def as_record(self) -> CallRecord:
        assert self.outcome != "cut off"
        chat = self.folder / "chat.json"
        messages = _read_json(chat) if chat.exists() else []
        return CallRecord(
            self.name,
            self.step,
            self.outcome,
            tuple(self.problems),
            tuple(Message(**message) for message in messages),
            tuple(sorted(self.folder.glob("sessions/*"), key=_number)),
            self.end or (self.turns[-1].commit if self.turns else None),
        )


type Session = tuple[str, Sequence[Mapping[str, Any]]]
"""An agent's name, and the entries of its chat."""


class Machine(NamedTuple):
    """Which sandbox provider has a sandbox or a save."""

    use: str
    options: Mapping[str, Any]
    """As in the settings, so that a later run can ask the same one."""


class Save(NamedTuple):
    """What a sandbox provider keeps of an item's history."""

    id: str
    machine: Machine
    until: float
    """When it expires, in seconds since the Unix epoch."""


@dataclass
class _Kept:
    """What `machine.json` says."""

    machines: dict[str, Machine] = field(default_factory=dict)
    save: Save | None = None


class ItemWriter:
    """One item's folder in the record, while a run writes it."""

    def __init__(self, folder: Path, secrets: Secrets) -> None:
        self.id = folder.name
        self.history = folder / _HISTORY
        """What the history of the item keeps on this computer. Nothing else looks into it."""
        self._folder = folder
        self._results = folder.parents[1] / "results" / self.id
        self._secrets = secrets
        self._unused: list[SavedCall] = []
        """The calls that were saved before the item started, and that it has not come to."""
        self._numbers = itertools.count(1)
        self._kept = _kept(folder)

    def status(self) -> Status | None:
        """How the item ended, or None if it has to run."""
        return (_outcome(self._folder) or {"status": None})["status"]

    def input(self) -> str | None:
        """What `end` was told of the item's own folder, for an item that has ended."""
        return (_outcome(self._folder) or {}).get("input")

    def restart(self, *, forgive: bool, redo: Collection[str]) -> None:
        """Forget how the item ended, and the saved calls in the steps that `redo` names. With `forgive`, also forget
        its rejections, but a loop that was rejected can go on."""
        for call in self._calls():
            forgiven = forgive and call.until_again
            if not {*steps_in(call.step), *call.steps}.isdisjoint(redo) or (forgiven and not call.turns):
                _delete(call.folder)
            elif forgiven:
                call = call.cut_off([turn._replace(attempts=0) for turn in call.turns])
                _write_json(call.folder / _CALL, _as_json(call))
        # Not before the rest, so that an item that was not made ready still counts as ended.
        (self._folder / "outcome.json").unlink(missing_ok=True)
        # And these after it, so that no item counts as done without them.
        for folder in (self._results, self._folder / WORKSPACE, self._folder / LAST_ATTEMPT):
            shutil.rmtree(folder, ignore_errors=True)
        for unfinished in self._folder.glob(".new-*.json"):
            unfinished.unlink()

    # Its sandboxes and its last save

    @property
    def machines(self) -> Mapping[str, Machine]:
        """The sandboxes that nobody has stopped, by their ID."""
        return {**self._kept.machines}

    @property
    def save(self) -> Save | None:
        return self._kept.save

    def note_machine(self, id: str, machine: Machine | None) -> None:
        """Note that a sandbox runs, or with None, that it was stopped."""
        if machine:
            self._kept.machines[id] = machine
        else:
            self._kept.machines.pop(id, None)
        self._write_kept()

    def note_save(self, save: Save) -> None:
        self._kept.save = save
        self._write_kept()

    def _write_kept(self) -> None:
        self._folder.mkdir(parents=True, exist_ok=True)
        save = self._kept.save
        kept = {
            "machines": {id: machine._asdict() for id, machine in self._kept.machines.items()},
            "save": save and {**save._asdict(), "machine": save.machine._asdict()},
        }
        _write_json(self._folder / _MACHINE, self._secrets.clean(readable(kept)))

    # Its saved calls

    def start(self) -> set[CommitId]:
        """Begin with the calls that were saved so far. Return the commits that these need."""
        (self._folder / CALLS).mkdir(parents=True, exist_ok=True)
        for name in (RESULTS, WORKSPACE, LAST_ATTEMPT):
            shutil.rmtree(self._folder / f".new-{name}", ignore_errors=True)
        self._unused = self._calls()
        self._numbers = itertools.count(1 + max((_number(call.folder) for call in self._unused), default=0))
        return set().union(*(call.commits() for call in self._unused))

    def keep_only(self, there: Collection[CommitId]) -> tuple[int, int]:
        """Forget what needs other commits than those in `there`. Return how many finished calls and turns can be
        reused, and how many cannot any more."""
        before = sum(call.worth for call in self._unused)
        kept = []
        for call in self._unused:
            if left := call.left_with(there):
                kept.append(left)
            else:
                _delete(call.folder)
        self._unused = kept
        now = sum(call.worth for call in kept)
        return now, before - now

    def claim(self, key: str, place: str, holds: Callable[[SavedCall], bool]) -> SavedCall | None:
        """A saved call to use for the one at `place`, if there is one for which `holds` is true. No other call gets
        it, so three equal calls stay three."""
        fitting = [call for call in self._unused if call.key == key and holds(call)]
        if not fitting:
            return None
        # Equal calls may come in any order, and each should get its own result again.
        chosen = min(fitting, key=lambda call: (call.place != place, call.outcome == "cut off"))
        self._unused.remove(chosen)
        return chosen

    def save_call(
        self, call: SavedCall, chat: Sequence[Message], sessions: Sequence[Session], *, replaces: SavedCall | None
    ) -> SavedCall:
        """Save `call`, and then delete the one that it `replaces`."""
        number = next(self._numbers)
        new = self._folder / CALLS / f".new-{number}"
        new.mkdir()
        call = replace(call, replaces=replaces and replaces.folder.name)
        if chat:
            _write_json(new / "chat.json", self._secrets.clean([asdict(message) for message in chat]))
        for n, (agent, entries) in enumerate(sessions, start=1):
            path = new / "sessions" / f"{n:02}-{_file_name(agent)}.jsonl"
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"".join(_to_bytes(self._secrets.clean(entry)) + b"\n" for entry in entries))
        _write_json(new / _CALL, self._secrets.clean(_as_json(call)))
        folder = new.rename(new.with_name(f"{number:04}-{_file_name(call.name)}"))
        if replaces:
            _delete(replaces.folder)
        return replace(call, folder=folder)

    def _calls(self) -> list[SavedCall]:
        """The saved calls. What a crash left of others is deleted."""
        calls = _saved_calls(self._folder)
        for folder in {*self._folder.glob(f"{CALLS}/*")} - {call.folder for call in calls}:
            shutil.rmtree(folder, ignore_errors=True)
        return calls

    # Its files

    def new_folder(self, name: str) -> Path:
        """An empty folder for `end` to put in its place. `name` is `RESULTS`, `WORKSPACE` or `LAST_ATTEMPT`."""
        new = self._folder / f".new-{name}"
        new.mkdir()
        return new

    def end(
        self, status: Status, reason: str | None, problems: Sequence[str], value: Any, *, input: str | None
    ) -> None:
        """Put every `new_folder` in its place, and say how the item ended. `value` is what `readable` gives. `input` is
        a hash of the item's own folder, if it has one."""
        self._folder.mkdir(parents=True, exist_ok=True)
        for name in (RESULTS, WORKSPACE, LAST_ATTEMPT):
            new, place = self._folder / f".new-{name}", self._results if name == RESULTS else self._folder / name
            if new.exists() and (name == RESULTS) == (status == "done"):
                place.parent.mkdir(exist_ok=True)
                new.rename(place)
        ended = {"status": status, "reason": reason, "problems": problems, "value": value, "input": input}
        _write_json(self._folder / "outcome.json", self._secrets.clean(ended))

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
            self._items[id] = ItemWriter(self.path / "items" / id, self.secrets)
        return self._items[id]

    def close(self) -> None:
        if self._events:
            self._events.close()


def steps_in(path: str) -> set[str]:
    """The names of the steps in a path such as `field_guide/draft#2`."""
    return {part.partition("#")[0] for part in path.split("/")}


RESULTS, WORKSPACE, LAST_ATTEMPT, CALLS = "results", "workspace", "last-attempt", "calls"
"""The folders of an item: three in which its files come home, and one with its saved calls."""

_CALL, _MACHINE, _HISTORY = "call.json", "machine.json", "history"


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


def _outcome(folder: Path) -> dict[str, Any] | None:
    path = folder / "outcome.json"
    return _read_json(path) if path.exists() else None


def _kept(folder: Path) -> _Kept:
    path = folder / _MACHINE
    if not path.exists():
        return _Kept()
    told = _read_json(path)
    machines, save = {id: Machine(**machine) for id, machine in told["machines"].items()}, told["save"]
    return _Kept(machines, save and Save(save["id"], Machine(**save["machine"]), save["until"]))


def _saved_calls(folder: Path) -> list[SavedCall]:
    """The calls of an item, in the order they were saved, without those that a later one replaced."""
    calls = []
    for path in sorted((path for path in folder.glob(f"{CALLS}/*") if not path.name.startswith(".")), key=_number):
        with suppress(FileNotFoundError):  # A run may replace a call while someone reads the record.
            told = _read_json(path / _CALL)
            turns = [Turn(*turn) for turn in told.pop("turns")]
            calls.append(SavedCall(**told, turns=turns, folder=path))
    replaced = {call.replaces for call in calls}
    return [call for call in calls if call.folder.name not in replaced]


def _file_name(name: str) -> str:
    return re.sub(r"[^\w.-]", "_", name)


def _number(folder: Path) -> int:
    return int(folder.name.partition("-")[0])


def _delete(folder: Path) -> None:
    waste = folder.rename(folder.with_name(f".old-{folder.name}"))
    shutil.rmtree(waste, ignore_errors=True)


def _as_json(call: SavedCall) -> dict[str, Any]:
    return {name: value for name, value in vars(call).items() if name != "folder"}


def _to_bytes(value: Any) -> bytes:
    # A file name that is not UTF-8 has characters that cannot be encoded. As JSON escapes, they survive.
    return json.dumps(value, ensure_ascii=False).encode(errors="backslashreplace")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_bytes())
    except ValueError as error:  # A run that is killed leaves no such file.
        raise MinicombError(f"{path} is damaged ({error}); if the record was copied, copy it again") from error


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
