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
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass, fields, is_dataclass, replace
from importlib import import_module
from importlib.metadata import version
from operator import attrgetter
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Literal

from minicomb.engine.codec import decode, encode
from minicomb.engine.events import Event, RunState, Status, fold
from minicomb.engine.secrets import Secrets
from minicomb.errors import MinicombError, Reject, SettingsError, instead, nearest
from minicomb.protocols import Message
from minicomb.settings import Settings
from minicomb.workspace import Workspace, copy_folder

FORMAT = 1
"""The number of the record's format. Raise it with any change after which older records cannot be read, or are read
wrongly."""


@dataclass(frozen=True)
class CallRecord:
    """One saved call of an item."""

    name: str
    """What was called: a step's name, `<agent>.work`, `verify` or `solve`."""
    step: str
    outcome: Literal["done", "rejected"]
    files: Workspace
    """The workspace after the call, or the last attempt's files when it was rejected."""
    problems: tuple[str, ...]
    messages: tuple[Message, ...]
    """The chat, for a call that had one."""
    sessions: tuple[Path, ...] = ()
    """A file for each chat with an agent whose harness gives its session."""


@dataclass(frozen=True)
class ItemRecord:
    id: str
    status: Status
    reason: str | None
    problems: tuple[str, ...]
    value: Any
    """What the pipeline returned."""
    workspace: Workspace
    """The item's files after the last step that finished."""
    results: Workspace | None
    """The files that the pipeline `makes`, for an item that is done."""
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
        folder = self.path / "items" / id
        ended = _outcome(folder) or {"problems": [], "value": None}
        workspace, new, results = folder / "workspace", folder / _NEXT, self.path / "results" / id
        return ItemRecord(
            id=id,
            status=items[id].status,
            reason=items[id].reason,
            problems=tuple(ended["problems"]),
            value=ended["value"],
            # A crash while `workspace` was being replaced leaves only the new one.
            workspace=Workspace(new if new.exists() and not workspace.exists() else workspace),
            results=Workspace(results) if results.exists() else None,
            calls=[call.as_record() for call in _saved_calls(folder) if call.outcome != "cut off"],
        )

    def saved_calls(self, id: str) -> list[SavedCall]:
        """The saved calls of an item, also those that were cut off and can go on."""
        return _saved_calls(self.path / "items" / id)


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
    run = json.loads((record / "run.json").read_bytes())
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


@dataclass(frozen=True)
class SavedCall:
    """A call in the record: one that finished, or one that was cut off and can go on.

    Its folder holds `call.json`, with the fields below, `files/`, `chat.json` for a call that had one, `sessions/` with
    a file for each agent whose harness gives its session, and a folder for each workspace in its result. A workspace
    in a folder that `ItemWriter.new_folder` made stays there, and `result` says where that is.
    """

    name: str
    step: str
    place: str
    """Where it was in the item, such as `field_guide/draft#2/writer.work`."""
    key: str
    """A hash of its name, files and arguments."""
    uses: Mapping[str, str | None]
    """What it used in the settings, such as `agent.writer`, and a hash of the values that count."""
    outcome: Literal["done", "rejected", "cut off"]
    until_again: bool = False
    """Whether `--again rejected` makes it again."""
    attempts: int | None = None
    """The attempts used when it goes on from `files`, or None if it would start afresh."""
    problems: Sequence[str] = ()
    rejection: str | None = None
    """The class of the `Reject`. `result` then holds its attributes."""
    result: Any = None
    """The value, as `codec` encodes it."""
    replaces: str | None = None
    """The folder of the call that this one took the place of. A crash may have left it there."""
    folder: Path = Path()

    @property
    def files(self) -> Workspace:
        return Workspace(self.folder / "files")

    def load(self) -> Any:
        """The value it returned, or the `Reject` it raised, with workspaces of its own. Raise `LookupError` when a
        class or a function in it is not in the code any more, or when a folder in it is gone or cannot be read."""
        result = decode(self.result, self._fork)
        if self.rejection is None:
            return result
        # Without `__init__`, because a pipeline's own class may take any arguments.
        rejection = _find_class(self.rejection).__new__(_find_class(self.rejection))
        rejection.args = (result["reason"],)
        vars(rejection).update(result)
        return rejection

    def _fork(self, name: str) -> Workspace:
        folder = self.folder / name
        try:
            os.listdir(folder)  # A copy of a folder that is gone would be empty.
            return Workspace(folder).fork()
        except (FileNotFoundError, NotADirectoryError, PermissionError) as error:
            raise LookupError(f"{folder} is gone or cannot be read") from error

    def as_record(self) -> CallRecord:
        assert self.outcome != "cut off"
        chat = self.folder / "chat.json"
        messages = json.loads(chat.read_bytes()) if chat.exists() else []
        return CallRecord(
            self.name,
            self.step,
            self.outcome,
            self.files,
            tuple(self.problems),
            tuple(Message(**message) for message in messages),
            tuple(sorted(self.folder.glob("sessions/*"), key=_number)),
        )


type Session = tuple[str, Sequence[Mapping[str, Any]]]
"""An agent's name, and the entries of its chat."""


def can_be_raised_again(rejection: Reject) -> bool:
    """Whether a later run can read it back. It cannot when its class was defined in a function, or when it holds
    something that minicomb cannot save."""
    try:
        decode(encode(vars(rejection), lambda _: ""), lambda _: Workspace(Path()))
        return _find_class(_class_name(rejection)) is type(rejection)
    except (LookupError, TypeError):
        return False


class ItemWriter:
    """One item's folder in the record, while a run writes it."""

    def __init__(self, folder: Path, secrets: Secrets) -> None:
        self.id = folder.name
        self._folder = folder
        self._results = folder.parents[1] / "results" / self.id
        self._secrets = secrets
        self._unused: list[SavedCall] = []
        """The calls of earlier runs that this one has not come to."""
        self._numbers = itertools.count(1)
        self._showing = threading.Lock()
        self._copies = Path()
        self._input: str | None = None
        self._stay: list[Path] = []
        """What `new_folder` made."""

    def status(self) -> Status | None:
        """How the item ended, or None if it has to run."""
        return (_outcome(self._folder) or {"status": None})["status"]

    def input(self) -> str | None:
        """What `start` was told of its folder, for an item that has ended."""
        return (_outcome(self._folder) or {}).get("input")

    def restart(self, *, forgive: bool, redo: Collection[str]) -> None:
        """Forget how the item ended, and the saved calls in the steps that `redo` names. With `forgive`, also forget
        its rejections, but a loop that was rejected can go on."""
        for call in self._calls():
            forgiven = forgive and call.until_again
            if not steps_in(call.step).isdisjoint(redo) or (forgiven and call.attempts is None):
                _delete(call.folder)
            elif forgiven:
                call = replace(call, outcome="cut off", until_again=False, problems=(), rejection=None, result=None)
                _write_json(call.folder / "call.json", _as_json(call))
        # Not before the rest, so that an item that was not made ready still counts as ended.
        (self._folder / "outcome.json").unlink(missing_ok=True)
        # And these after it, so that no item counts as done without them.
        shutil.rmtree(self._results, ignore_errors=True)

    def start(self, files: Workspace, copies: Path, input: str | None) -> None:
        """Begin with `files`, and with the calls that earlier runs saved. All private copies are in `copies`. `input`
        is a hash of the item's own folder, if it has one."""
        self._input = input
        (self._folder / "calls").mkdir(parents=True, exist_ok=True)
        self._copies = copies
        self._unused = self._calls()
        self._numbers = itertools.count(1 + max((_number(call.folder) for call in self._unused), default=0))
        self.show(files, PurePosixPath())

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

    def save(
        self,
        call: SavedCall,
        files: Workspace,
        result: Any,
        chat: Sequence[Message],
        sessions: Sequence[Session],
        *,
        replaces: SavedCall | None,
    ) -> SavedCall:
        """Save `call` with its files and its result, which may be a `Reject`, and then delete the call it `replaces`.

        A key in a private copy is replaced there too, so that the pipeline sees what a resumed run would see.
        """
        call_number = next(self._numbers)
        new = self._folder / "calls" / f".new-{call_number}"
        new.mkdir()
        names: dict[Path, str] = {}

        def keep(ws: Workspace) -> str:
            path = ws.path.resolve()
            if any(path.is_relative_to(folder) for folder in self._stay):
                return os.path.relpath(path, new.resolve())
            if ws.path not in names:
                names[ws.path] = f"files-{len(names) + 1}" if names else "files"
                self._copy(ws, new / names[ws.path])
            return names[ws.path]

        keep(files)
        if isinstance(result, Reject):
            call = replace(call, rejection=_class_name(result), problems=result.problems)
            result = vars(result)
        call = replace(call, result=encode(result, keep), replaces=replaces and replaces.folder.name)
        if chat:
            _write_json(new / "chat.json", self._secrets.clean([asdict(message) for message in chat]))
        for number, (agent, entries) in enumerate(sessions, start=1):
            path = new / "sessions" / f"{number:02}-{_file_name(agent)}.jsonl"
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"".join(_to_bytes(self._secrets.clean(entry)) + b"\n" for entry in entries))
        _write_json(new / "call.json", self._secrets.clean(_as_json(call)))
        folder = new.rename(new.with_name(f"{call_number:04}-{_file_name(call.name)}"))
        if replaces:
            _delete(replaces.folder)
        return replace(call, folder=folder)

    def show(self, files: Workspace, place: PurePosixPath) -> None:
        """Make `workspace/`, or the folder at `place` in it, equal `files`. Keys are replaced as in `save`."""
        workspace, new = self._folder / "workspace", self._folder / _NEXT
        with self._showing:  # Steps on two folders of the workspace may end at the same time.
            shutil.rmtree(new, ignore_errors=True)
            if place == PurePosixPath():
                self._copy(files, new)
            else:
                copy_folder(workspace, new)
                self._secrets.clean_files(files.path)
                Workspace(new).copy(files.path, str(place))
            old = self._folder / ".old-workspace"
            shutil.rmtree(old, ignore_errors=True)
            if workspace.exists():
                workspace.rename(old)
            new.rename(workspace)
            shutil.rmtree(old, ignore_errors=True)

    def prepare_results(self, patterns: Sequence[str]) -> None:
        """Copy the files in `workspace/` that match `patterns`, or all of them without any, for `end` to deliver."""
        new = self._folder / _NEW_RESULTS
        shutil.rmtree(new, ignore_errors=True)
        new.mkdir()
        # With a pattern, no link arrives that leads out of the workspace.
        Workspace(new).adopt(Workspace(self._folder / "workspace"), *(patterns or ["**"]))

    def end(self, status: Status, reason: str | None, problems: Sequence[str], value: Any) -> None:
        """`value` is what `readable` gives. An item that is done needs `prepare_results` first."""
        new = self._folder / _NEW_RESULTS
        if status == "done":
            self._results.parent.mkdir(exist_ok=True)
            new.rename(self._results)
        shutil.rmtree(new, ignore_errors=True)
        ended = {"status": status, "reason": reason, "problems": problems, "value": value, "input": self._input}
        _write_json(self._folder / "outcome.json", self._secrets.clean(ended))

    def new_folder(self, group: str, name: str) -> Path:
        """An empty folder in the folder `group` of the record, named after the item and `name`. If what is in it is a
        workspace in a call's result, `save` makes no second copy."""
        for number in itertools.count(1):
            folder = self._folder.parents[1] / group / f"{_file_name(self.id)}-{_file_name(name)}-{number}"
            with suppress(FileExistsError):
                folder.mkdir(parents=True)
                self._stay.append(folder.resolve())
                return folder
        raise AssertionError("the numbers never end")

    def owns(self, files: Workspace) -> bool:
        """Whether `files` is one of the item's private copies, and not a folder of the user's."""
        return files.path.is_relative_to(self._copies)

    def _copy(self, files: Workspace, to: Path) -> None:
        if not self.owns(files):
            files = files.fork()
        self._secrets.clean_files(files.path)
        copy_folder(files.path, to)

    def _calls(self) -> list[SavedCall]:
        """The saved calls. What a crash left of others is deleted."""
        calls = _saved_calls(self._folder)
        for folder in {*self._folder.glob("calls/*")} - {call.folder for call in calls}:
            shutil.rmtree(folder, ignore_errors=True)
        return calls


class RecordWriter:
    """The record while a run writes it. No other run can use it until `close`, or until this process ends."""

    def __init__(self, path: Path, secrets: Secrets) -> None:
        self.path = path
        self.secrets = secrets
        self.state = RunState()
        self._events: BinaryIO | None = None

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
        return ItemWriter(self.path / "items" / id, self.secrets)

    def close(self) -> None:
        if self._events:
            self._events.close()


def steps_in(path: str) -> set[str]:
    """The names of the steps in a path such as `field_guide/draft#2`."""
    return {part.partition("#")[0] for part in path.split("/")}


_NEXT = ".new-workspace"
_NEW_RESULTS = ".new-results"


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
    return json.loads(path.read_bytes()) if path.exists() else None


def _saved_calls(folder: Path) -> list[SavedCall]:
    """The calls of an item, in the order they were saved, without those that a later one replaced."""
    calls = []
    for path in sorted((path for path in folder.glob("calls/*") if not path.name.startswith(".")), key=_number):
        with suppress(FileNotFoundError):  # A run may replace a call while someone reads the record.
            calls.append(SavedCall(**json.loads((path / "call.json").read_bytes()), folder=path))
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


def _write_json(path: Path, value: Any) -> None:
    new = path.with_name(f".new-{path.name}")
    new.write_bytes(_to_bytes(value))
    new.replace(path)


def _class_name(value: object) -> str:
    return f"{type(value).__module__}:{type(value).__qualname__}"


def _find_class(name: str) -> type[Reject]:
    """Raise `LookupError` when it is not in the code any more."""
    module, _, path = name.partition(":")
    try:
        found = attrgetter(path)(import_module(module))
    except (ImportError, AttributeError) as error:
        raise LookupError(f"{name} is not in the code any more") from error
    if not (isinstance(found, type) and issubclass(found, Reject)):
        raise LookupError(f"{name} is no longer a rejection")
    return found


def readable(value: Any) -> Any:
    """`value` as JSON for people: a dataclass as an object, a check by its name, and a workspace as the names of its
    files."""
    if isinstance(value, Workspace):
        return value.files()
    if isinstance(value, Mapping):
        return {str(name): readable(each) for name, each in value.items()}
    if isinstance(value, list | tuple):
        return [readable(each) for each in value]
    if hasattr(value, "judge"):
        return str(value.name)
    if is_dataclass(value):
        return {each.name: readable(getattr(value, each.name)) for each in fields(value)}
    return value if value is None or isinstance(value, bool | int | float | str) else str(value)
