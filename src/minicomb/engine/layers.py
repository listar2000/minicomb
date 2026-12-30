"""Views that are all on one machine, of a provider that has `mounts`.

A view shows a commit through OverlayFS, and what its turn changed becomes a folder of contents there. `on_machine.py`
does what has to be done there, one process for each question. The commits are on this computer too, so contents come
here only when somebody reads them.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import tempfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterator, Mapping
from contextlib import AbstractContextManager, asynccontextmanager, contextmanager, suppress
from contextvars import copy_context
from dataclasses import replace
from pathlib import Path
from typing import Any

from minicomb.engine import trees
from minicomb.engine.history import KEPT_S, Reading, ViewSpec
from minicomb.engine.home import Home
from minicomb.engine.store import Store, from_json
from minicomb.engine.trees import CommitId, Committed, File, Names, new_id
from minicomb.engine.waiting import in_thread, to_the_end
from minicomb.errors import FileProblem, MinicombError, SandboxEnded, SaveGone, SettingsError, TransientError
from minicomb.folders import content_of, files_and_links
from minicomb.protocols import WORKSPACE, ExecResult, Sandbox, SandboxProvider, SandboxSpec

MODULES = ("errors", "folders", "patterns", "engine/on_machine", "engine/secrets", "engine/store", "engine/trees")
"""What runs on the machine."""

PLACE = "/mc"
"""The folder on the machine that holds everything."""

SETUP = """\
lacks_tools() {
    for tool in python3 ip iptables curl; do command -v $tool > /dev/null || return 0; done
    return 1
}
if lacks_tools && command -v apt-get > /dev/null; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq || exit 1
    apt-get install -y -qq --no-install-recommends python3 iproute2 iptables curl ca-certificates || exit 1
fi
case $(uname -m) in
    x86_64) name=amd64 hash=647c77b65c8b2c43eb463eebda3959d9efc24e2aac3a8ac440dd2c75b12ec811 ;;
    aarch64) name=arm64 hash=4e5aa1ae3ad2f665f4d33d4305bf371ae7e2e83c7d73335f5e296d6ee34e8fca ;;
esac
if ! lacks_tools; then
    folder=/usr/local/lib/minicomb
    mkdir -p $folder
    curl -fsSL --retry 5 -o $folder/crun \\
        https://github.com/containers/crun/releases/download/1.32/crun-1.32-linux-$name-disable-systemd || exit 1
    echo "$hash  $folder/crun" | sha256sum -c > /dev/null || exit 1
    chmod +x $folder/crun
fi
"""
"""Installs what the machine needs beside its image. `crun` makes and ends the box of each turn. Where something cannot
be installed, `_Machine.prepare` says so."""

HELPER = f"""exec python3 -X utf8 -S -E -c '
import sys
sys.path.insert(0, "{PLACE}/helper")
from minicomb.engine import on_machine
on_machine.main()'"""
CHECK_PYTHON = "python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))'"

ASK_LIMIT_S = 1800
KILL_LIMIT_S = 30
STOP_LIMIT_S = 60
LAST_SAVE_LIMIT_S = 120
QUIET_S = 2
"""A save begins when nothing was asked of the machine for this long. At some providers, whatever is asked during a save
waits for its end."""
MOST_UNSAVED_S = 120
"""How long a save waits for that at most. When a machine is lost, this much work may have to be done again."""
LOST_LIMIT_S = 5
"""How long to try to stop a machine that is lost."""


class _Ended(Exception):
    """A machine has ended, so nothing is to be repeated on it."""


class Layers:
    """Until something has to run, there is no machine. One that is started has nothing, or what the save has. It gets a
    commit when a view shows it."""

    def __init__(
        self,
        home: Home,
        *,
        provider: SandboxProvider,
        spec: Callable[[str], SandboxSpec],
        saved: str | None,
        on_machine: Callable[[str, bool], None],
        on_start: Callable[[str | None], AbstractContextManager[None]],
        on_saved: Callable[[str, float], None],
    ) -> None:
        self.home = home
        self._provider = provider
        self._spec = spec
        self._saved = saved
        self._on_machine = on_machine
        self._on_start = on_start
        self._on_saved = on_saved
        self._context = copy_context()
        """Starting and saving the machine concern the whole item, and not the call that happens to need it."""
        self._machine: _Machine | None = None
        self._starting, self._giving = asyncio.Lock(), asyncio.Lock()
        self._saving: asyncio.Task[None] | None = None
        self._is_saved = True
        self._ending = asyncio.Event()
        self._folders: set[str] = set()
        """The folders of contents that the machine has."""
        self._safe: list[str] = []
        """Those that the last save has."""
        self._commits: set[CommitId] = set()
        """The commits that the machine knows."""

    @property
    def machine(self) -> Sandbox | None:
        return self._machine.sandbox if self._machine else None

    async def holds(self) -> Collection[str]:
        if self._saved:
            await self.running()
        return self._folders

    async def bring(self, files: Collection[File]) -> None:
        if missing := await in_thread(self.home.missing, files):
            machine = await self.running()
            await self._bring(machine, {file.place: file for file in missing}, self.home.brought)

    async def _bring(self, machine: _Machine, files: Mapping[str, File], store: Store) -> None:
        async def bring() -> None:
            there = new_id()
            await machine.ask("pick", places=[*files], folder=there)
            with store.work() as work:
                await machine.download(there, work / "new")
                await in_thread(move_in, work / "new")

        def move_in(new: Path) -> None:
            for place, file in files.items():
                if not (new / place).is_file() or content_of(new / place).hash != file.hash:
                    raise TransientError("a part of the files got lost on their way from the machine")
                store.place(file).parent.mkdir(parents=True, exist_ok=True)
                (new / place).replace(store.place(file))

        await self.reach(machine, bring)

    async def open(self, at: CommitId, spec: ViewSpec) -> _View:
        reading = {name: (it.commit, it.folder) for name, it in spec.reading.items() if isinstance(it, Reading)}
        await self.give(at, *(commit for commit, _ in reading.values()))
        # The rest is for the helper, and for what the provider itself runs there.
        shown = {"sees": spec.sees, "writes": spec.writes, "evidence": spec.evidence, "folder": spec.folder}
        asked = {"at": at, **shown, "memory_mb": self._spec("default").memory_mb * 7 // 8}
        view = _View(self, at, spec)
        await self.ask("open_view", view=view.id, spec=asked, reading=reading)
        return view

    async def give(self, *commits: CommitId) -> None:
        """Give the machine these commits, and those that they came from, with their contents (N4)."""
        machine = await self.running()
        async with self._giving:
            store = self.home.store
            with store.work() as work:

                def collect() -> dict[str, str]:
                    line = {id for commit in commits for id in store.line(commit)} - self._commits
                    for id in line:
                        places = {file.place.partition("/")[0] for file in store.changed(id).values() if file}
                        for folder in places - self._folders - {""}:
                            source = store.folder / "files" / folder
                            if not (work / folder).exists():
                                Store.lay_out(work / folder, {name: source / name for name in files_and_links(source)})
                    return {id: store.commit(id) for id in line}

                new = await in_thread(collect)
                folders = {path.name for path in work.iterdir()}

                async def take() -> None:
                    there = new_id() if folders else None
                    if there:
                        await machine.upload(work, there)
                    await machine.ask("take", commits=new, uploaded=there)

                if new:
                    await self.reach(machine, take)
                    self._commits |= new.keys()
                    self._folders |= folders

    def note(self, id: CommitId) -> None:
        """A turn has made a commit."""
        self._commits.add(id)
        self._folders.add(id)
        self._save_soon()

    async def close(self) -> None:
        if not self.home.is_over:
            settling, lost = asyncio.create_task(self._settle()), asyncio.create_task(self.home.lost.wait())
            try:
                await asyncio.wait({settling, lost}, timeout=LAST_SAVE_LIMIT_S, return_when=asyncio.FIRST_COMPLETED)
            finally:
                settling.cancel()
                lost.cancel()
        self.home.closed.set()
        if self._saving:
            self._saving.cancel()
        if self._machine:
            limit_s = LOST_LIMIT_S if self.home.lost.is_set() else STOP_LIMIT_S
            await to_the_end(self._stop(self._machine, limit_s))

    async def ask(self, do: str, **arguments: Any) -> dict[str, Any]:
        """Ask the helper on the machine, which is started if there is none."""
        machine = await self.running()
        return await self.reach(machine, lambda: machine.ask(do, **arguments))

    async def reach[T](self, machine: _Machine, operation: Callable[[], Awaitable[T]]) -> T:
        """Do something with a machine that may be repeated. If that does not help, the machine is lost."""

        async def once() -> T:
            try:
                return await operation()
            except SandboxEnded as error:
                raise _Ended(str(error)) from error  # So nothing is to be repeated on it.

        try:
            return await self.home.repeat(once)
        except (_Ended, TransientError) as error:
            if machine is not self._machine:  # It is only being prepared, so nothing is lost with it.
                raise TransientError(str(error)) from error
        await self.home.lose()

    async def _settle(self) -> None:
        """Wait for the last save."""
        self._ending.set()
        if self._saving:
            await asyncio.wait({self._saving})
        if self._safe:
            await in_thread(self.home.store.forget, self._safe)

    # The machine

    async def running(self) -> _Machine:
        async with self._starting:
            if not self._machine:
                self._machine = await self._context.run(asyncio.create_task, self.home.repeat(self._ready))
        return self._machine

    async def _ready(self) -> _Machine:
        """A machine with what the save has, if there is one. If it ends on the way, this starts again with another one,
        because nobody has worked on it yet."""
        spec, store = self._spec("default"), self.home.store
        settings, noted = await in_thread(_settings_of, spec), store.folder / "settings"
        machine, folders = None, list[str]()
        if self._saved:
            with suppress(SaveGone):
                machine, folders = await self._new_machine(spec, self._saved)
        if (
            machine and not self.home.reads_only and noted.read_text() != settings
        ):  # The history moves to a machine with the new ones (F9).
            try:
                files = await in_thread(self._files_in, folders)
                await self._bring(machine, files, store)
            finally:
                await to_the_end(self._stop(machine))
            machine, folders, self._saved = None, [], None
        if not machine:
            self._saved = None
            machine, folders = await self._new_machine(spec, None)
            await in_thread(noted.write_text, settings)
        self._folders, self._safe = set(folders), folders
        return machine

    def _files_in(self, folders: Collection[str]) -> dict[str, File]:
        """All that these folders have for a commit of the store, by the place."""
        store = self.home.store
        files = (file for id in store.commits() for file in store.changed(id).values() if file)
        return {file.place: file for file in files if file.place.partition("/")[0] in folders}

    async def _new_machine(self, spec: SandboxSpec, saved: str | None) -> tuple[_Machine, list[str]]:
        """A machine that is ready, and the folders of contents that it has."""
        try:
            with self._on_start(saved):
                sandbox = await self._provider.create(replace(spec, setup=SETUP + spec.setup, saved=saved))
                self._on_machine(sandbox.id, True)
                machine = _Machine(sandbox)
                try:
                    return machine, await machine.prepare()
                except BaseException:
                    await to_the_end(self._stop(machine))
                    raise
        except FileProblem as problem:  # It is about the settings, and no agent can change those.
            raise SettingsError(f"sandbox.default: `build` does not build: {problem.reason}") from problem

    async def _stop(self, machine: _Machine, limit_s: float = STOP_LIMIT_S) -> None:
        with suppress(MinicombError, TimeoutError):  # Then the record goes on naming it.
            async with asyncio.timeout(limit_s):
                await self.home.repeat(machine.sandbox.stop)
                self._on_machine(machine.sandbox.id, False)

    def _save_soon(self) -> None:
        """Save the machine in the background, once it is quiet. If a save is under way, another one follows it (F2)."""
        self._is_saved = not self._provider.saves
        if not self._is_saved and not self._saving:
            self._saving = self._context.run(asyncio.create_task, self._save())

    async def _save(self) -> None:
        assert self._machine
        machine = self._machine
        try:
            while not self._is_saved:
                latest = time.monotonic() + MOST_UNSAVED_S
                while (wait_s := min(machine.quiet_in(), latest - time.monotonic())) > 0 and not self._ending.is_set():
                    with suppress(TimeoutError):
                        await asyncio.wait_for(self._ending.wait(), wait_s)
                self._is_saved = True
                folders = (await self.ask("name_safe"))["folders"]
                try:
                    saved, seconds = await self.home.repeat(machine.save)
                except SandboxEnded:
                    await self.home.lose()
                except MinicombError:  # The save before is still there, and the next commit tries again.
                    self._is_saved = False
                    return
                older, self._saved, self._safe = self._saved, saved, folders
                self._on_saved(saved, seconds)
                if older:
                    with suppress(MinicombError):  # It ends by itself after KEPT_S.
                        await self._provider.forget(older)
        finally:
            self._saving = None


class _View:
    """A view on the machine, where `id` is its name."""

    def __init__(self, layers: Layers, at: CommitId, spec: ViewSpec) -> None:
        self.id = new_id()
        self._layers = layers
        self._home = layers.home
        self._at = at
        self._spec = spec
        self._box = 1
        """The number of the box in which commands run now. Each turn has a new one."""
        self._answer: tuple[CommitId, Committed] | None = None
        self._lock = asyncio.Lock()
        self._is_closed = False

    async def exec(
        self,
        command: str,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        stdin: str | None = None,
        timeout_s: float | None = None,
        on_output: Callable[[str], None] | None = None,
    ) -> ExecResult:
        if "\0" in command:
            raise ValueError("a command cannot contain a NUL character")
        given = {"cwd": cwd or WORKSPACE, "env": {**self._spec.env, **(env or {})}, "timeout_s": timeout_s}
        return await self._home.do(self._exec(f"{command}\0{stdin or ''}", given, on_output))

    async def _exec(self, stdin: str, given: Mapping[str, Any], on_output: Callable[[str], None] | None) -> ExecResult:
        machine = await self._layers.running()
        box = self._box
        try:
            result, is_over = await machine.run(stdin, on_output, view=self.id, box=box, **given)
        except SandboxEnded:
            await self._home.lose()
        except TransientError:
            await self._stop(box)  # This also finds out whether the machine is lost.
            raise
        except asyncio.CancelledError:
            if not self._home.is_over:
                with suppress(MinicombError, TimeoutError):  # Otherwise it ends with its turn.
                    async with asyncio.timeout(KILL_LIMIT_S):
                        await self._stop(box)
            raise
        if is_over:
            self._leave(box)
        return result

    async def _stop(self, box: int) -> None:
        """End a box. A command that is still on its way there does nothing."""
        self._leave(box)
        await self._layers.ask("stop", view=self.id, box=box)

    def _leave(self, box: int) -> None:
        self._box = max(self._box, box + 1)

    async def commit(self, id: CommitId) -> Committed:
        async def commit() -> Committed:
            async with self._lock:
                if not self._answer or self._answer[0] != id:
                    self._answer = id, await self._commit(id)
                return self._answer[1]

        return await self._home.do(commit())

    async def _commit(self, id: CommitId) -> Committed:
        box, store, folder = self._box, self._home.store, self._spec.folder
        self._leave(box)
        said = await self._layers.ask("commit", view=self.id, id=id, box=box, keys=self._home.secrets.forms)
        changed = from_json(said["changed"])

        def keep() -> dict[str, Collection[str]]:
            before = trees.inside(store.tree(self._at), folder)
            if changed:
                store.make(id, self._at, trees.under(folder, changed))
            return trees.kinds_of({*changed}, before, {name: file for name, file in changed.items() if file})

        done = trees.committed(said["commit"], await in_thread(keep))
        if changed:
            self._layers.note(id)
        self._at = said["commit"]
        put_back, left_out = (
            Names(said[kind]["count"], tuple(said[kind]["first"])) for kind in ("put_back", "left_out")
        )
        return replace(done, put_back=put_back, left_out=left_out)

    async def move(self, to: CommitId) -> None:
        async def move() -> None:
            async with self._lock:
                box = self._box
                self._leave(box)
                await self._layers.give(to)
                await self._layers.ask("move", view=self.id, to=to, box=box)
                self._at = to

        await self._home.do(move())

    async def close(self) -> None:
        if not self._is_closed and not self._home.is_over:
            self._is_closed = True
            await self._home.do(self._layers.ask("close", view=self.id))


class _Machine:
    """Talks to `on_machine.py` in a sandbox."""

    def __init__(self, sandbox: Sandbox) -> None:
        self.sandbox = sandbox
        self._asking = 0
        self._last = time.monotonic()
        """When something last began or ended here."""
        self._copies = 0
        self._no_copy, self._no_save = asyncio.Event(), asyncio.Event()
        self._no_copy.set()
        self._no_save.set()

    def quiet_in(self) -> float:
        """In how many seconds it can be quiet at the earliest. Commands that are running in views do not count."""
        return QUIET_S if self._asking else self._last + QUIET_S - time.monotonic()

    @contextmanager
    def _in_use(self) -> Iterator[None]:
        self._asking += 1
        try:
            yield
        finally:
            self._asking -= 1
            self._last = time.monotonic()

    @asynccontextmanager
    async def _copying(self) -> AsyncIterator[None]:
        while not self._no_save.is_set():
            await self._no_save.wait()
        self._copies += 1
        self._no_copy.clear()
        try:
            with self._in_use():
                yield
        finally:
            self._copies -= 1
            if not self._copies:
                self._no_copy.set()

    async def upload(self, source: Path, name: str) -> None:
        """Bring a folder there, as `name` in `stage/`."""
        async with self._copying():
            await self.sandbox.upload(source, f"{PLACE}/stage/{name}")

    async def download(self, name: str, target: Path) -> None:
        async with self._copying():
            await self.sandbox.download(f"{PLACE}/stage/{name}", target)

    async def save(self) -> tuple[str, float]:
        """Save the history, and say how many seconds that took. No folder is on its way meanwhile, because at Sail a
        save cuts it off."""
        self._no_save.clear()
        try:
            await self._no_copy.wait()
            started = time.monotonic()
            return await self.sandbox.save(PLACE, KEPT_S), time.monotonic() - started
        finally:
            self._no_save.set()

    async def prepare(self) -> list[str]:
        """Bring the helper there, and let it make the machine ready. Return the folders of contents that it has."""
        if (await self.sandbox.exec(CHECK_PYTHON, timeout_s=ASK_LIMIT_S)).exit_code:
            raise _unfit("has no Python 3.9 or newer")
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "minicomb/engine").mkdir(parents=True)
            for module in MODULES:
                shutil.copy(Path(__file__).parents[1] / f"{module}.py", f"{folder}/minicomb/{module}.py")
            for package in ("minicomb", "minicomb/engine"):
                (Path(folder) / package / "__init__.py").touch()
            await self.sandbox.upload(Path(folder), f"{PLACE}/helper")
        return (await self.ask("prepare"))["folders"]

    async def ask(self, do: str, **arguments: Any) -> dict[str, Any]:
        """Asking again is always fine."""
        with self._in_use():
            result = await self.sandbox.exec(HELPER, stdin=_request(do, arguments), timeout_s=ASK_LIMIT_S)
        hash, _, text = result.stdout.partition(" ")
        if _hash(text) != hash:
            said = result.stderr.strip()[-1000:]
            raise TransientError(f"the machine gave no whole answer to `{do}`, exit code {result.exit_code}: {said}")
        answer = json.loads(text)
        match answer.get("problem"):
            case None:
                return answer
            case "image":
                raise _unfit(answer["text"])
            case "machine":
                raise SettingsError(
                    f"sandbox.default: a view does not start on its machine: {answer['text']}\nIt has to be a virtual "
                    "machine with a new Linux, as those of Modal and Sail are"
                )
            case "lost":
                raise TransientError(answer["text"])
        raise MinicombError(f"`{do}` failed on the machine: {answer['text']}")

    async def run(
        self, stdin: str, on_output: Callable[[str], None] | None, **arguments: Any
    ) -> tuple[ExecResult, bool]:
        """Run a command in a view. `stdin` starts with the command and a NUL. Return its result, and whether its box
        ended with it."""
        mark = new_id()
        self._last = time.monotonic()
        try:
            result = await self.sandbox.exec(
                HELPER, stdin=_request("run", {**arguments, "mark": mark}) + stdin, on_output=on_output
            )
        finally:
            self._last = time.monotonic()
        said = re.search(f"{mark}(.*?){mark}", result.stderr, re.DOTALL)
        # Without the mark, something killed the helper.
        end: dict[str, Any] = json.loads(said[1]) if said else {"problem": result.stderr}
        if not said or "problem" in end:
            raise TransientError(f"a command did not run to its end: {end['problem']}")
        stderr = result.stderr[: said.start()] + result.stderr[said.end() :]
        return ExecResult(end["exit_code"], result.stdout, stderr), end["is_over"]


def _unfit(problem: str) -> SettingsError:
    return SettingsError(
        f"sandbox.default: its image {problem}; use one that is based on Debian or Ubuntu, or install python3, "
        "iproute2, iptables and curl in it"
    )


def _request(do: str, arguments: Mapping[str, Any]) -> str:
    """In ASCII, so names that are no text arrive as they are."""
    text = json.dumps({"do": do, **arguments})
    return f"{len(text)} {_hash(text)}\n{text}"


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode(errors="replace")).hexdigest()


def _settings_of(spec: SandboxSpec) -> str:
    """What a machine cannot change once it is there. Its lifetime begins anew with each."""
    build = spec.build and [(name, *content_of(spec.build / name)) for name in files_and_links(spec.build)]
    hosts = None if spec.network else sorted(spec.reachable)
    return json.dumps([spec.image, build, spec.setup, spec.cpus, spec.memory_mb, spec.network, hosts])
