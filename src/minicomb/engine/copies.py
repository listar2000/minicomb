"""Views that each have a sandbox of their own, as with Docker.

The files are copied into the sandbox before a reply, and back after it. In between, the sandbox is restarted, which
ends all that the reply left running."""

from __future__ import annotations

import asyncio
import base64
import os
import shutil
import time
from collections.abc import Awaitable, Callable, Collection, Mapping
from contextlib import suppress
from dataclasses import replace
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any

from minicomb.engine import trees
from minicomb.engine.history import Reading, ViewSpec
from minicomb.engine.home import Home, aside
from minicomb.engine.store import Store
from minicomb.engine.trees import CommitId, Committed, File, Tree
from minicomb.errors import FileProblem, MinicombError, SettingsError, TransientError
from minicomb.folders import files_and_links, new_folder
from minicomb.protocols import READING, WORKSPACE, ExecResult, Sandbox, SandboxProvider, SandboxSpec
from minicomb.waiting import in_thread, to_the_end


class Copies:
    """It asks for no save, because all contents stay on this computer. So it has no use for `saved` and `on_saved`."""

    def __init__(
        self,
        home: Home,
        *,
        provider: SandboxProvider,
        spec: Callable[[str], SandboxSpec],
        saved: tuple[str, str] | None,
        on_machine: Callable[[str, bool], None],
        on_saved: Callable[[str, str, float], None],
    ) -> None:
        self.home = home
        self._provider = provider
        self._spec = spec
        self._on_machine = on_machine
        self._views: set[_View] = set()

    async def holds(self) -> Collection[CommitId]:
        return ()

    async def bring(self, files: Collection[File]) -> None:
        pass

    async def close(self) -> Collection[CommitId]:
        self.home.closed.set()
        await asyncio.gather(*(view.close() for view in [*self._views]))
        return ()

    async def open(self, at: CommitId, spec: ViewSpec) -> _View:
        try:
            sandbox = await self.home.repeat(lambda: self._provider.create(self._spec(spec.sandbox)))
        except FileProblem as problem:  # It is about the settings, and no agent can change those.
            raise SettingsError(f"sandbox.{spec.sandbox}: `build` does not build: {problem.reason}") from problem
        view = _View(self, sandbox, at, spec)
        self._views.add(view)
        try:
            self._on_machine(sandbox.id, True)
            await view.begin()
            if self.home.closed.is_set():
                raise asyncio.CancelledError
        except BaseException:
            await view.close()
            raise
        return view

    async def stop(self, view: _View, sandbox: Sandbox) -> None:
        """Stop the sandbox of a view, however often this is cancelled meanwhile, because it costs money."""

        async def stop() -> None:
            try:
                async with asyncio.timeout(_LIMIT_S):
                    await sandbox.stop()
            except TimeoutError as error:
                raise TransientError(f"a sandbox did not stop within {_LIMIT_S} seconds") from error

        async def stop_or_leave() -> None:
            with suppress(TransientError):  # Then the record goes on naming it.
                await self.home.repeat(stop)
                self._on_machine(sandbox.id, False)

        await to_the_end(stop_or_leave())
        self._views.discard(view)


_LIMIT_S = 60
"""How long it may take to stop a sandbox, or to end what a reply left running."""

_NO_FILES = "find . ! -type f ! -type d ! -type l"
"""Finds pipes, sockets and devices, which a copy cannot have."""

_LOOK = f"""\
date +%s%N | grep -E '^[0-9]{{19}}$' || echo $(($(date +%s) + 1))000000000
if [ -L {WORKSPACE} ] || [ ! -d {WORKSPACE} ]; then rm -rf {WORKSPACE}; mkdir {WORKSPACE}; fi
cd {WORKSPACE} && {_NO_FILES} -print0 | base64 && echo - && find . -type f -printf '%T@ %P\\0' 2> /dev/null | base64"""
"""Prints the time, which some images only know in seconds, then these, and then when each file changed. A reply may
have removed the folder, or put a link there."""


class _View:
    """A commit in a sandbox of its own."""

    def __init__(self, copies: Copies, sandbox: Sandbox, at: CommitId, spec: ViewSpec) -> None:
        self._copies = copies
        self._home = copies.home
        self._store = copies.home.store
        self._sandbox = sandbox
        self._spec = spec
        self._at = self.at = at
        self.memo = None
        self._has_begun = False
        """Whether a command ran since the last commit, so that there is a reply to end."""
        self._running = 0
        """How many commands did not return yet."""
        self._files: Tree = {}
        """What the view shows from the next reply on, and what is beside it. The times are those that the files have in
        the view, which may be later than in the commit."""
        self._ended = 0
        """When the last reply ended, by the clock of the sandbox."""
        self._beside: Tree = {}
        """What the replies before left beside the commit (W3)."""
        self._own: Store | None = None
        """Has the contents of these, because no commit does."""
        self._no_files: set[str] = set()
        """What this reply left that is no file, folder or link. It is noted before it is removed, because whoever asks
        for the end of a reply may be cut off, and ask again."""
        self._answer: tuple[CommitId, Committed] | None = None
        self._lock = asyncio.Lock()
        self._is_closed = False

    async def begin(self) -> None:
        await self._show(self._at)
        for name, files in self._spec.reading.items():
            assert isinstance(files, Reading)
            tree = await in_thread(self._store.tree, files.commit)
            await self._upload(trees.inside(tree, files.folder), f"{READING}/{name}")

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
        async with self._lock:
            if self._is_closed:
                raise MinicombError("this view is closed")
            if not self._has_begun:
                await self._upload(self._files, WORKSPACE)
                self._has_begun = True
        variables = {**self._spec.env, **(env or {})}
        run = partial(
            self._sandbox.exec,
            command,
            cwd=cwd or WORKSPACE,
            env=variables,
            stdin=stdin,
            timeout_s=timeout_s,
            on_output=on_output,
        )
        began = time.monotonic()
        try:
            ran = await self._home.do(self._count(run))
        except asyncio.CancelledError:
            await to_the_end(self._cut_off())
            raise
        except TransientError:
            # The message may be sent again, but only if the sandbox is still there. With the lock, because it cannot be
            # reached while it restarts.
            async with self._lock:
                if not self._is_closed:
                    await self._home.reach(lambda: self._sandbox.exec("true", timeout_s=_LIMIT_S))
            raise
        # A command may also end with 124 by itself.
        if ran.exit_code == 124 and timeout_s is not None and time.monotonic() - began >= timeout_s:
            await self._cut_off()
        return ran

    async def commit(self, id: CommitId, memo: Any = None) -> Committed:
        return await self._home.do(self._commit(id))

    async def move(self, to: CommitId, memo: Any = None) -> None:
        async with self._lock:
            await self._show(to)

    async def leave(self) -> None:
        await self.close()

    async def close(self) -> None:
        if not self._is_closed:
            self._is_closed = True
            await self._copies.stop(self, self._sandbox)
            async with self._lock:  # Somebody may still be at work in there.
                await in_thread(self._keep_beside, None)

    async def _commit(self, id: CommitId) -> Committed:
        async with self._lock:
            if self._answer and self._answer[0] == id:
                return self._answer[1]
            if not self._has_begun:  # No command ran, so nothing changed.
                answer = Committed(self._at, left_out=trees.names_of(self._home.secrets.clean([*self._beside])))
            else:
                answer = await self._end_reply(id)
                await self._show(answer.commit)
            self._answer = id, answer
            return answer

    async def _show(self, at: CommitId) -> None:
        """Show this commit from the next reply on, with what can stay beside it (W8)."""
        files, beside = await in_thread(self._files_at, at)
        self._at, self._has_begun, self._files, self._beside, self._no_files = at, False, files, beside, set()

    def _files_at(self, at: CommitId) -> tuple[Tree, Tree]:
        tree = self._store.tree(at)
        trees.check_folder(tree, self._spec.folder)
        shown = self._shown(tree)
        beside = {name: self._beside[name] for name in trees.fitting_beside(shown, self._beside)}
        files = shown | beside
        if self._ended:  # What the reply did not leave like this is newer than all that it built (W2, W8).
            for name, file in files.items():
                was = self._files.get(name)
                files[name] = replace(file, time=was.time if was and was.hash == file.hash else self._ended)
        return files, beside

    async def _count(self, run: Callable[[], Awaitable[ExecResult]]) -> ExecResult:
        self._running += 1
        try:
            return await run()
        finally:
            self._running -= 1

    async def _cut_off(self) -> None:
        """End all of the reply, because one of its commands took too long or was cancelled (W10)."""
        async with self._lock:
            if self._has_begun and not self._home.lost.is_set():
                await self._home.reach(self._end_all)

    async def _end_all(self) -> None:
        """End all that runs in the sandbox, also a command that was still on its way there."""
        if self._is_closed:  # Then the sandbox is stopped, and all ends with it.
            return
        try:
            async with asyncio.timeout(_LIMIT_S):
                await self._sandbox.restart()
                while self._running:
                    await asyncio.sleep(0.05)
                    await self._sandbox.restart()
        except TimeoutError as error:
            raise TransientError(f"what a reply left running did not end within {_LIMIT_S} seconds") from error

    async def _end_reply(self, id: CommitId) -> Committed:
        await self._home.reach(self._end_all)
        found = await self._home.reach(lambda: self._sandbox.exec(_LOOK, timeout_s=_LIMIT_S))
        if found.exit_code:
            raise MinicombError(f"what a reply left in {WORKSPACE} could not be listed: {found.stderr[-500:]}")
        ended, rest = found.stdout.split("\n", 1)
        names, printed = (os.fsdecode(base64.b64decode(part)).split("\0")[:-1] for part in rest.split("-\n"))
        self._ended = int(ended)
        self._no_files |= {name[2:] for name in names}
        times = {name: int(Decimal(time) * 10**9) for time, name in (line.split(" ", 1) for line in printed)}
        if self._no_files:
            await self._home.reach(
                lambda: self._sandbox.exec(f"{_NO_FILES} -delete", cwd=WORKSPACE, timeout_s=_LIMIT_S)
            )
        with aside() as folder:
            await self._home.reach(lambda: self._sandbox.download(WORKSPACE, folder / "all"))
            return await in_thread(self._sort, folder / "all", times, id)

    def _sort(self, all: Path, times: Mapping[str, int], id: CommitId) -> Committed:
        """Make the commit of a reply that left these files."""
        own, secrets = Store(new_folder()), self._home.secrets
        own.prepare()
        for name in times.keys() & {*files_and_links(all)}:  # Docker copies it in whole seconds, too coarse for `make`.
            os.utime(all / name, ns=(times[name], times[name]), follow_symlinks=False)
        left = own.take_in(all, secrets)
        shutil.rmtree(all)  # Each content has only one name now, so no copy is needed to keep it.
        commit, folder = self._store.tree(self._at), self._spec.folder
        before = trees.inside(commit, folder)
        reply = trees.sort_reply(before, self._shown(commit), self._spec.writes, left, self._no_files, secrets)
        changed = trees.difference(before, reply.files)
        for file in changed.values():
            if file and file.link is None:
                self._store.keep(own.place(file.hash), file.hash)
        if changed:
            self._store.make(id, self._at, trees.under(folder, changed))
        self._files, self._beside = left, reply.beside
        self._keep_beside(own)
        left_out = secrets.clean([*reply.left_out])
        kinds = trees.kinds_of({*changed}, before, reply.files) | {"put_back": reply.put_back, "left_out": left_out}
        return trees.committed(id if changed else self._at, kinds)

    def _keep_beside(self, own: Store | None) -> None:
        """From now on, `own` has what is beside the commit, and nothing else."""
        if self._own:
            shutil.rmtree(self._own.folder)
        self._own = own
        if own:
            needed = {own.place(file.hash) for file in self._beside.values() if file.link is None}
            for path in (own.folder / "data").iterdir():
                if path not in needed:
                    path.unlink()

    def _place(self, file: File) -> Path:
        return self._own.place(file.hash) if self._own and not self._own.lacks(file) else self._home.place(file)

    def _shown(self, tree: Tree) -> dict[str, File]:
        spec = self._spec
        return trees.shown_by(trees.inside(tree, spec.folder), spec.sees, spec.writes, spec.evidence)

    async def _upload(self, files: Tree, target: str) -> None:
        with self._store.work() as work:
            await in_thread(partial(self._home.lay_out, files, work, is_read_only=True, place=self._place))
            await self._home.reach(lambda: self._sandbox.upload(work, target))
