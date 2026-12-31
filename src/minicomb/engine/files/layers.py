"""The views of an item, which are all on one machine.

A view shows a commit through OverlayFS, so no content is copied for it, however large the workspace is. `on_machine.py`
does what has to be done there, one process for each question. The commits are on this computer too, so the machine gets
one when a view needs it, and contents come here only when somebody reads them. What only the machine has would be lost
with it, so its provider saves it in the background, and the next machine starts from the last save.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import shutil
import tempfile
import time
from collections.abc import AsyncIterator, Callable, Collection, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager, nullcontext, suppress
from contextvars import copy_context
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from minicomb.engine.files import trees
from minicomb.engine.files.history import KEPT_S, Reading, ViewSpec
from minicomb.engine.files.store import Store
from minicomb.engine.files.trees import CommitId, Committed, File, Names, new_id
from minicomb.errors import FileProblem, MinicombError, SandboxEnded, SaveGone, SettingsError, TransientError
from minicomb.folders import content_of, files_and_links
from minicomb.protocols import WORKSPACE, ExecResult, Sandbox, SandboxProvider, SandboxSpec
from minicomb.waiting import in_thread, to_the_end

if TYPE_CHECKING:
    from minicomb.engine.files.home import Home

MODULES = (
    "errors",
    "folders",
    "patterns",
    "engine/files/on_machine",
    "engine/files/relay",
    "engine/secrets",
    "engine/files/store",
    "engine/files/trees",
    "providers",
)
"""What runs on the machine."""

PLACE = "/mc"
"""The folder on the machine that holds everything."""

PIECE = 1 << 20
"""Contents of up to this many bytes in all travel in a question or an answer, and more of them as files."""

SETUP = """\
lacking() {
    python3 -S -E -c 'import json' 2> /dev/null || echo python3  # Debian also has a minimal one, without its library.
    for tool in ip:iproute2 iptables curl; do command -v ${tool%:*} > /dev/null || echo ${tool#*:}; done
}
if [ -n "$(lacking)" ] && command -v apt-get > /dev/null; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq || exit 1
    apt-get install -y -qq --no-install-recommends $(lacking) ca-certificates || exit 1
fi
case $(uname -m) in
    x86_64) name=amd64 hash=647c77b65c8b2c43eb463eebda3959d9efc24e2aac3a8ac440dd2c75b12ec811 ;;
    aarch64) name=arm64 hash=4e5aa1ae3ad2f665f4d33d4305bf371ae7e2e83c7d73335f5e296d6ee34e8fca ;;
esac
if [ -z "$(lacking)" ]; then
    folder=/usr/local/lib/minicomb
    mkdir -p $folder
    curl -fsSL --retry 5 -o $folder/crun.$$ \\
        https://github.com/containers/crun/releases/download/1.32/crun-1.32-linux-$name-disable-systemd || exit 1
    echo "$hash  $folder/crun.$$" | sha256sum -c > /dev/null || exit 1
    chmod +x $folder/crun.$$
    mv $folder/crun.$$ $folder/crun  # Whoever finds it there can use it.
fi
"""
"""Installs what the machine needs and its image lacks. `crun` makes and ends the box of each reply. Where something
cannot be installed, `_Machine.prepare` says so."""

HELPER = f"""exec python3 -X utf8 -S -E -c '
import sys
sys.path.insert(0, "{PLACE}.helper")
from minicomb.engine.files import on_machine
on_machine.main()'"""
CHECK_PYTHON = "python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))'"

ASK_LIMIT_S = 1800
KILL_LIMIT_S = 120
STOP_LIMIT_S = 60
SAVE_LIMIT_S = 900
LAST_SAVE_LIMIT_S = 120
QUIET_S = 2
"""A save begins when nothing was asked of the machine for this long. At some providers, whatever is asked during a save
waits for its end."""
SAVE_PAUSE = 9
"""And not before this many times as long as the last save took, so that saves take at most a tenth of the time."""
MOST_UNSAVED_S = 120
"""How long a save waits for that at most. When a machine is lost, this much work may have to be done again."""
WORKING_SAVE_S = 300
"""While an agent works, a save is asked for this long after the last time, although there is no new commit."""
LOST_LIMIT_S = 5
"""How long to try to stop a machine that is lost."""


async def try_machine(provider: SandboxProvider, spec: SandboxSpec) -> None:
    """Start a machine, let it try the box of an empty view, and stop it. Raise `SettingsError` if it cannot work."""
    sandbox = await _create(provider, replace(_with_tools(spec), kept=PLACE))
    try:
        await _Machine(sandbox).prepare(views=True, is_saved=False)
    finally:
        await to_the_end(sandbox.stop())


def _with_tools(spec: SandboxSpec) -> SandboxSpec:
    return replace(spec, setup=SETUP + spec.setup)


async def _create(provider: SandboxProvider, spec: SandboxSpec) -> Sandbox:
    try:
        return await provider.create(spec)
    except FileProblem as problem:  # It is about the settings, and no agent can change those.
        raise SettingsError(f"sandbox.default: `build` does not build: {problem.reason}") from problem


class Layers:
    """Until something has to run, there is no machine. One that is started has nothing, or what the save has."""

    def __init__(
        self,
        home: Home,
        *,
        provider: SandboxProvider,
        spec: Callable[[], SandboxSpec],
        saved: tuple[str, str] | None,
        on_machine: Callable[[str, bool], None],
        on_saved: Callable[[str, str, float], None],
    ) -> None:
        self.home = home
        self._provider = provider
        self._spec = spec
        self._saved, self._settings = saved, ""
        """The last save with a hash of the settings of its machine, and that of the machine that runs."""
        self._on_machine = on_machine
        self._on_saved = on_saved
        self._context = copy_context()
        """Starting and saving the machine concern the whole item, and not the call that happens to need it."""
        self._machine: _Machine | None = None
        self._starting, self._giving = asyncio.Lock(), asyncio.Lock()
        self._saving: asyncio.Task[None] | None = None
        self._asked = self._covered = 0
        """How many saves were asked for so far, and how many of these the last finished one covers."""
        self._next_save = 0.0
        """When another save may begin."""
        self._asked_at = time.monotonic()
        """When somebody last asked for one."""
        self._ending = asyncio.Event()
        self._commits: set[CommitId] = set()
        """Those that the machine has with all contents, each with the one before it. A save is only told these."""
        self._uploads: list[str] = []
        """Those of `_give` that the machine may still have something of."""
        self._safe: Collection[CommitId] = ()
        """Those that the last save has."""

    @property
    def machine(self) -> Sandbox | None:
        return self._machine.sandbox if self._machine else None

    @property
    def known(self) -> list[CommitId] | None:
        """For `on_machine.commit` and `move`."""
        return [*self._commits] if getattr(self._provider, "saves_in_place", False) else None

    async def holds(self) -> Collection[CommitId]:
        """The commits whose contents are on the machine. It is started if there is a save. Raise `SaveGone` if the
        provider does not have the save any more. From then on, there is none."""
        if self._saved:
            await self.running()
        return self._commits

    async def bring(self, files: Collection[File]) -> None:
        """Bring the contents of these files to `Home.brought`."""
        machine = await self.running()
        await self.home.reach(lambda: self._bring(machine, files, self.home.brought))

    async def open(self, at: CommitId, spec: ViewSpec) -> _View:
        """As `History.open`."""
        view = _View(self, spec)
        reading = {name: (it.commit, it.folder) for name, it in spec.reading.items() if isinstance(it, Reading)}
        shown = {"sees": spec.sees, "writes": spec.writes, "evidence": spec.evidence, "folder": spec.folder}
        # The rest is for the helper, and for what the provider itself runs there.
        memory_mb = self._spec().memory_mb * 7 // 8
        asked = {"at": at, **shown, "reading": reading, "memory_mb": memory_mb, "privileged": spec.privileged}
        asked["name"] = spec.name
        needed = [at, *(commit for commit, _ in reading.values())]
        view.is_open(**await self.ask_about(needed, "open_view", view=view.id, spec=asked))
        return view

    async def close(self) -> Collection[CommitId]:
        """As `History.close`. Return the commits whose contents the last save has."""
        is_late: object = False
        if not self.home.is_over:
            settling, lost = asyncio.create_task(self._settle()), asyncio.create_task(self.home.lost.wait())
            try:
                await asyncio.wait({settling, lost}, timeout=LAST_SAVE_LIMIT_S, return_when=asyncio.FIRST_COMPLETED)
                is_late = self._saving and self._covered < self._asked and not self.home.is_over
            finally:
                settling.cancel()
                lost.cancel()
        self.home.closed.set()
        if saving := self._saving:
            saving.cancel()
            await asyncio.wait({saving}, timeout=STOP_LIMIT_S)
        if self._machine:
            limit_s = LOST_LIMIT_S if self.home.lost.is_set() else STOP_LIMIT_S
            await to_the_end(self._stop(self._machine, limit_s))
        if is_late:
            self.home.on_unsaved(f"the last save took longer than {LAST_SAVE_LIMIT_S} s")
        return self._safe

    async def ask(self, do: str, **arguments: Any) -> dict[str, Any]:
        """Ask the helper on the machine, which is started if there is none."""
        machine = await self.running()
        return await self.home.reach(lambda: machine.ask(do, **arguments))

    async def ask_about(self, commits: Collection[CommitId], do: str, **arguments: Any) -> dict[str, Any]:
        """Ask something that needs these commits. What the machine does not have of them goes along."""
        machine = await self.running()
        async with self._giving:
            new, contents = await in_thread(self._unknown, commits)
            if sum(file.size for file in contents.values()) > PIECE:
                await self.home.reach(lambda: self._give(machine, new, contents))
                self._commits |= new.keys()
                new, contents = {}, {}
        read = self.home.store.place
        blobs = await in_thread(lambda: [base64.b64encode(read(hash).read_bytes()).decode() for hash in contents])
        if new:
            arguments["new"] = {"commits": new, "blobs": blobs, "uploads": []}
        said = await self.ask(do, **arguments)
        self._commits |= new.keys()
        return said

    def note(self, id: CommitId) -> None:
        """A reply has made a commit on the machine."""
        self._commits.add(id)
        self.save_soon()

    def _unknown(self, commits: Collection[CommitId]) -> tuple[dict[CommitId, str], dict[str, File]]:
        """What the machine does not have of these commits and of those that they came from, and the files whose
        contents are here, by their hashes. The other contents were made in views, so the machine has them."""
        store, waiting = self.home.store, [*commits]
        new, contents = dict[CommitId, str](), dict[str, File]()
        while waiting:
            if (id := waiting.pop()) not in self._commits and id not in new:
                new[id] = store.commit(id)
                parent, changed = store.read(id)
                waiting += [parent] if parent else []
                contents |= {f.hash: f for f in changed.values() if f and f.link is None and not store.lacks(f)}
        return new, contents

    async def _give(self, machine: _Machine, commits: Mapping[CommitId, str], contents: Mapping[str, File]) -> None:
        needed = (await machine.ask("lacks", hashes=[*contents]))["hashes"]
        self._uploads.append(new_id())
        async with _work(self.home.store) as work:
            files = {hash: contents[hash] for hash in needed}
            await in_thread(partial(self.home.lay_out, files, work, is_read_only=True))
            await machine.upload(work, self._uploads[-1])
        await machine.ask("take", commits=commits, blobs=[], uploads=self._uploads)
        self._uploads.clear()

    async def _bring(self, machine: _Machine, files: Collection[File], store: Store) -> None:
        hashes = sorted({file.hash for file in files})

        def take_in(work: Path, contents: Sequence[str]) -> None:
            for number, content in enumerate(contents):
                (work / str(number)).write_bytes(base64.b64decode(content))
            for path in work.iterdir():
                store.keep(path, content_of(path).hash)
            if self.home.missing(files):
                raise TransientError("a part of the files got lost on their way from the machine")

        async with _work(store) as work:
            if sum(file.size for file in files) <= PIECE:
                contents = (await machine.ask("contents", hashes=hashes))["contents"]
            else:
                there, contents = new_id(), []
                try:
                    await machine.ask("lay_out", hashes=hashes, folder=there)
                    await machine.download(there, work)
                finally:
                    with suppress(MinicombError, TimeoutError):
                        async with asyncio.timeout(KILL_LIMIT_S):
                            await machine.ask("discard", folder=there)
            await in_thread(take_in, work, contents)

    async def _settle(self) -> None:
        """Wait for the last save."""
        self._ending.set()
        self._start_saving()
        if self._saving:
            await asyncio.wait({self._saving})

    # The machine

    async def running(self) -> _Machine:
        async with self._starting:
            if not self._machine:
                self._machine = await self._context.run(asyncio.create_task, self.home.repeat(self._ready))
        return self._machine

    async def _ready(self) -> _Machine:
        """A machine with what the save has, if there is one. If it ends on the way, this starts again with another one,
        because nobody has worked on it yet."""
        spec = self._spec()
        self._settings = await in_thread(_settings_of, spec)
        if self._saved:
            goes_on = self._saved[1] == self._settings and not self.home.reads_only
            try:
                machine, safe = await self._new_machine(spec, self._saved[0], views=goes_on)
                if self.home.reads_only or goes_on:
                    self._commits, self._safe = {*safe}, safe
                    return machine
                try:  # The history goes on with a machine that has the new ones (F9).
                    files = await in_thread(self._files_of, safe)
                    if missing := await in_thread(self.home.missing, files):
                        await self._bring(machine, missing, self.home.store)
                finally:
                    await to_the_end(self._stop(machine))
            except SaveGone:
                if self.home.reads_only:
                    raise
        return (await self._new_machine(spec, None, views=True))[0]

    def _files_of(self, commits: Collection[CommitId]) -> list[File]:
        store = self.home.store
        return [file for id in commits if store.has(id) for file in store.read(id)[1].values() if file]

    async def _new_machine(
        self, spec: SandboxSpec, saved: str | None, *, views: bool
    ) -> tuple[_Machine, list[CommitId]]:
        """A machine that is ready, and the commits that it has. Without `views`, it only reads what is `saved`."""
        if not self.home.reads_only:  # `fetch` has an image that can read a save as it is.
            spec = _with_tools(spec)
        machine = _Machine(await _create(self._provider, replace(spec, saved=saved, kept=PLACE if views else None)))
        try:
            self._on_machine(machine.sandbox.id, True)
            safe = await machine.prepare(views, bool(saved))
            if views and (new := [id for id in safe if not self.home.store.has(id)]):
                # The last run was killed before it heard of them.
                for id, commit in (await machine.ask("describe", commits=new))["commits"].items():
                    await in_thread(self.home.store.add, id, commit)
            return machine, safe
        except BaseException:
            await to_the_end(self._stop(machine))
            raise

    async def _stop(self, machine: _Machine, limit_s: float = STOP_LIMIT_S) -> None:
        with suppress(MinicombError, TimeoutError):  # Then the record goes on naming it.
            async with asyncio.timeout(limit_s):
                await self.home.repeat(machine.sandbox.stop)
                self._on_machine(machine.sandbox.id, False)

    def save_soon(self) -> None:
        """Save the machine in the background, once it is quiet. If a save is under way, another one follows it (F2)."""
        self._asked_at = time.monotonic()
        self._asked += 1
        self._start_saving()

    def _start_saving(self) -> None:
        if self._covered < self._asked and not self._saving and not self.home.is_over:
            self._saving = self._context.run(asyncio.create_task, self._save())

    @asynccontextmanager
    async def saving_now_and_then(self) -> AsyncIterator[None]:
        """Save also what is in no commit yet, while something goes on that takes long."""

        async def ask() -> None:
            while not self.home.is_over:
                if (wait_s := self._asked_at + WORKING_SAVE_S - time.monotonic()) > 0:
                    await asyncio.sleep(wait_s)
                else:
                    self.save_soon()

        asking = asyncio.create_task(ask())
        try:
            yield
        finally:
            asking.cancel()

    async def _save(self) -> None:
        try:
            while self._covered < self._asked:
                machine = await self.running()
                latest = time.monotonic() + MOST_UNSAVED_S
                while not self._ending.is_set():
                    now = time.monotonic()
                    wait_s = min(max(machine.quiet_in(), self._next_save - now), latest - now)
                    if wait_s <= 0:
                        break
                    with suppress(TimeoutError):
                        await asyncio.wait_for(self._ending.wait(), wait_s)
                asked = self._asked
                safe = (await self.ask("name_safe", commits=[*self._commits]))["commits"]
                try:
                    saved, seconds = await self.home.repeat(partial(machine.save, self.home.lost))
                except SandboxEnded:
                    raise
                except MinicombError as error:  # The save before is still there, and whoever asks next tries again.
                    self.home.on_unsaved(str(error))
                    if self._asked == asked:
                        return
                    continue
                self._next_save = time.monotonic() + SAVE_PAUSE * seconds
                self._on_saved(saved, self._settings, seconds)
                older, self._saved, self._safe, self._covered = self._saved, (saved, self._settings), safe, asked
                if older and older[0] != saved:
                    with suppress(MinicombError, TimeoutError):  # It ends by itself after KEPT_S.
                        async with asyncio.timeout(STOP_LIMIT_S):
                            await self._provider.forget(older[0])
        except Exception as error:  # Nobody waits for this, and without saves, a loss would cost everything.
            await self.home.lose(error)
        finally:
            self._saving = None


@asynccontextmanager
async def _work(store: Store) -> AsyncIterator[Path]:
    """An empty folder for unfinished work, on the same disk as the store."""
    folder = store.folder / "work" / new_id()
    folder.mkdir()
    try:
        yield folder
    finally:
        await in_thread(shutil.rmtree, folder, ignore_errors=True)


class _View:
    """A view on the machine, where `id` is its name."""

    def __init__(self, layers: Layers, spec: ViewSpec) -> None:
        self.id = new_id()
        self._layers = layers
        self._home = layers.home
        self._spec = spec
        self._box = 1
        """The number of the box in which commands run now. Each reply has a new one."""
        self._lock = asyncio.Lock()
        self._is_closed = False

    def is_open(self, id: str, at: CommitId, over: int, memo: Any) -> None:
        """Note what the machine says of the view, which may be one that came with a save."""
        self.id, self.at, self.memo = id, at, memo
        self._leave(over)

    async def exec(
        self,
        command: str,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        stdin: str | None = None,
        timeout_s: float | None = None,
        on_output: Callable[[str], None] | None = None,
        relay: str | None = None,
    ) -> ExecResult:
        if "\0" in command:
            raise ValueError("a command cannot contain a NUL character")
        env = {**self._spec.env, **(env or {})}
        given = {"cwd": cwd or WORKSPACE, "env": env, "timeout_s": timeout_s, "relay": relay}
        return await self._home.do(self._exec(f"{command}\0{stdin or ''}", given, on_output))

    async def _exec(self, stdin: str, given: Mapping[str, Any], on_output: Callable[[str], None] | None) -> ExecResult:
        machine = await self._layers.running()
        box = self._box
        try:
            # Only a view with a name is of any use to the next machine.
            async with self._layers.saving_now_and_then() if self._spec.name else nullcontext():
                result, is_over = await machine.run(stdin, on_output, view=self.id, box=box, **given)
        except SandboxEnded as error:
            await self._home.lose(error)
        except TransientError:
            await self._stop(box)  # This also finds out whether the machine is lost.
            raise
        except asyncio.CancelledError:
            if not self._home.is_over:
                with suppress(MinicombError, TimeoutError):  # Otherwise it ends with its reply.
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

    async def commit(self, id: CommitId, memo: Any = None) -> Committed:
        return await self._home.do(to_the_end(self._commit(id, memo)))

    async def _commit(self, id: CommitId, memo: Any) -> Committed:
        async with self._lock:
            box = self._box
            self._leave(box)
            keys = self._home.secrets.forms
            said = await self._layers.ask(
                "commit", view=self.id, id=id, box=box, keys=keys, memo=memo, known=self._layers.known
            )
            done = Committed(**{name: _names(some) for name, some in said["done"].items()})
            if said["made"]:
                await in_thread(self._home.store.add, id, said["made"])
                self._layers.note(id)
            elif memo is not None:  # The agent has said something, which only a save keeps.
                self._layers.save_soon()
            return done

    async def move(self, to: CommitId, memo: Any = None) -> None:
        await self._home.do(to_the_end(self._move(to, memo)))

    async def _move(self, to: CommitId, memo: Any) -> None:
        async with self._lock:
            trees.check_folder(await in_thread(self._home.store.tree, to), self._spec.folder)
            box = self._box
            self._leave(box)
            await self._layers.ask_about(
                [to], "move", view=self.id, to=to, box=box, memo=memo, known=self._layers.known
            )

    async def close(self) -> None:
        if not self._is_closed and not self._home.is_over:
            self._is_closed = True
            await self._home.do(self._layers.ask("close", view=self.id))
            if self._spec.name:  # Otherwise the next machine would find it again.
                self._layers.save_soon()

    async def leave(self) -> None:
        if not self._spec.name:
            await self.close()
        elif not self._is_closed and not self._home.is_over:
            self._is_closed = True
            await self._home.do(self._stop(self._box))
            self._layers.save_soon()


def _names(some: Any) -> Any:
    """A value of `Committed`, as it was before it was JSON."""
    return Names(some["count"], tuple(some["first"])) if isinstance(some, dict) else some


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
        """Bring a folder there, as `name` in `uploads/`."""
        async with self._copying():
            await self.sandbox.upload(source, f"{PLACE}/uploads/{name}")

    async def download(self, name: str, target: Path) -> None:
        """Bring a folder here that `lay_out` has made."""
        async with self._copying():
            await self.sandbox.download(f"{PLACE}.helper/out/{name}", target)

    async def save(self, lost: asyncio.Event) -> tuple[str, float]:
        """Save the history, and say how many seconds that took. No folder is on its way meanwhile, because at Sail a
        save cuts it off. After a loss, none begins: a machine with a full disk still answers, but its save must not
        replace the last good one (F2)."""
        self._no_save.clear()
        try:
            await self._no_copy.wait()
            if lost.is_set():
                raise SandboxEnded("it was lost before this save began")
            started = time.monotonic()
            async with asyncio.timeout(SAVE_LIMIT_S):
                return await self.sandbox.save(PLACE, KEPT_S), time.monotonic() - started
        except TimeoutError as error:
            raise TransientError(f"a save took longer than {SAVE_LIMIT_S} s") from error
        finally:
            self._no_save.set()

    async def prepare(self, views: bool, is_saved: bool) -> list[CommitId]:
        """Bring the helper there, and let it make the machine ready, for `views` too. Return the commits it has."""
        if (await self.sandbox.exec(CHECK_PYTHON, timeout_s=ASK_LIMIT_S)).exit_code:
            raise _unfit("has no Python 3.9 or newer")
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "minicomb/engine/files").mkdir(parents=True)
            for module in MODULES:
                shutil.copy(Path(__file__).parents[2] / f"{module}.py", f"{folder}/minicomb/{module}.py")
            for package in ("minicomb", "minicomb/engine", "minicomb/engine/files"):
                (Path(folder) / package / "__init__.py").touch()
            await self.sandbox.upload(Path(folder), f"{PLACE}.helper")
        return (await self.ask("prepare", views=views, is_saved=is_saved))["commits"]

    async def ask(self, do: str, **arguments: Any) -> dict[str, Any]:
        """Asking again is always fine."""
        with self._in_use():
            result = await self.sandbox.exec(HELPER, stdin=_request(do, arguments), timeout_s=ASK_LIMIT_S)
        if result.exit_code:  # Something killed the helper.
            said = result.stderr.strip()[-1000:]
            raise TransientError(f"the machine did not finish `{do}`, exit code {result.exit_code}: {said}")
        answer = json.loads(result.stdout)
        match answer.get("problem"):
            case None:
                return answer
            case "image":
                raise _unfit(answer["text"])
            case "machine":
                raise SettingsError(
                    f"sandbox.default: a view does not start on its machine: {answer['text']}\nIt needs Linux 6.8 or "
                    "newer, on which root may mount file systems and make networks and control groups"
                )
            case "lost":
                raise TransientError(answer["text"])
            case "full":  # A new machine from the last save has room again.
                raise SandboxEnded(answer["text"])
        raise MinicombError(f"`{do}` failed on the machine: {answer['text']}")

    async def run(
        self, stdin: str, on_output: Callable[[str], None] | None, *, timeout_s: float | None, **arguments: Any
    ) -> tuple[ExecResult, bool]:
        """Run a command in a view. `stdin` starts with the command and a NUL. Return its result, and whether its box
        ended with it. The helper keeps to `timeout_s`. If it does not answer, the provider ends it, but later than any
        save that holds it up."""
        mark = new_id()
        self._last = time.monotonic()
        try:
            result = await self.sandbox.exec(
                HELPER,
                stdin=_request("run", {**arguments, "timeout_s": timeout_s, "mark": mark}) + stdin,
                timeout_s=None if timeout_s is None else timeout_s + SAVE_LIMIT_S,
                on_output=on_output,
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
    return f"{len(text)}\n{text}"


def _settings_of(spec: SandboxSpec) -> str:
    """What a machine cannot change once it is there. Its lifetime begins anew with each."""
    build = spec.build and [(name, *content_of(spec.build / name)) for name in files_and_links(spec.build)]
    hosts = None if spec.network else sorted(spec.reachable)
    settings = [spec.image, build, spec.setup, spec.cpus, spec.memory_mb, spec.network, hosts]
    return hashlib.sha256(json.dumps(settings).encode()).hexdigest()
