"""What the Modal provider does itself, with processes on this machine in place of a Modal sandbox.

`tests/live/test_sandbox.py` runs it against Modal."""

import asyncio
import io
import os
import shutil
import signal
import tarfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import modal
import pytest
from modal.exception import ConflictError, ImageBuildError, InvalidError, NotFoundError
from modal.types import SandboxState

from minicomb.errors import FileProblem, MinicombError, SandboxEnded, SaveGone, SettingsError, TransientError
from minicomb.plugins.sandboxes.modal import KILL, ModalProvider, ModalSandbox
from minicomb.protocols import ExecResult, SandboxSpec


@pytest.fixture(autouse=True)
def groups(tmp_path_factory, monkeypatch) -> Path:
    """A folder in place of the control groups of a machine. `LocalSandbox` does what `cgroup.kill` does."""
    groups = tmp_path_factory.mktemp("groups")
    monkeypatch.setattr("minicomb.plugins.sandboxes.modal.GROUPS", str(groups))
    return groups


def aio(function: Callable[..., Awaitable[Any]]) -> Any:
    """A function as Modal offers it: `name.aio(...)` for async code."""
    return SimpleNamespace(aio=function)


class LocalSandbox:
    """The part of `modal.Sandbox` that the provider uses. Its commands run on this machine."""

    object_id = "sb-1"

    def __init__(self, path: str = "", error: Exception | None = None) -> None:
        self.exec = aio(self._exec)
        self.terminate = aio(self._terminate)
        self.status = aio(self._status)
        self.running = True
        self._path = path
        """A folder whose programs hide the machine's own."""
        self._error = error
        """What Modal raises after the first output."""

    async def _exec(self, *command: str, workdir: str | None = None, env: Any = None, **_: Any) -> Any:
        group = Path(command[-1])
        if KILL in command and group.exists():
            with suppress(FileNotFoundError, ProcessLookupError):
                os.killpg(os.getpgid(int((group / "cgroup.procs").read_text())), signal.SIGKILL)
            shutil.rmtree(group)
        pipe = asyncio.subprocess.PIPE
        environment = {**os.environ, "PATH": f"{self._path}:{os.environ['PATH']}", **(env or {})}
        process = await asyncio.create_subprocess_exec(
            *command, cwd=workdir, env=environment, stdin=pipe, stdout=pipe, stderr=pipe, start_new_session=True
        )
        stdin, stdout, stderr = process.stdin, process.stdout, process.stderr
        assert stdin and stdout and stderr

        async def pieces(stream: asyncio.StreamReader) -> AsyncIterator[bytes]:
            while piece := await stream.read(1):
                yield piece
                if self._error:
                    raise self._error

        async def drain() -> None:
            try:
                await stdin.drain()
            except ConnectionError as error:
                raise ConflictError("the process takes no more input") from error

        return SimpleNamespace(
            stdin=SimpleNamespace(write=stdin.write, write_eof=stdin.write_eof, drain=aio(drain)),
            stdout=pieces(stdout),
            stderr=pieces(stderr),
            wait=aio(process.wait),
        )

    async def _terminate(self) -> None:
        self.running = False

    async def _status(self) -> Any:
        state = SandboxState.READY if self.running else SandboxState.TERMINATED
        return SimpleNamespace(state=state, message="its lifetime is over")


def sandbox_on(local: Any) -> ModalSandbox:
    return ModalSandbox(local, ends_at=time.monotonic() + 60)


@pytest.mark.parametrize("ending", ["timeout", "cancelled", "lost connection"])
async def test_a_command_is_killed_with_everything_it_started(ending, tmp_path):
    command = "bash -c 'while sleep 0.02; do echo >> ticks; done' & until [ -s ticks ]; do sleep 0.02; done; "
    command += "echo x; sleep 60"
    started = asyncio.Event()
    lost = modal.exception.ServiceError("the connection was lost")
    sandbox = sandbox_on(LocalSandbox(error=lost if ending == "lost connection" else None))
    running = asyncio.create_task(
        sandbox.exec(
            command,
            cwd=str(tmp_path),
            timeout_s=0.5 if ending == "timeout" else None,
            on_output=lambda _: started.set(),
        )
    )
    await started.wait()
    if ending == "timeout":
        assert (await running).exit_code == 124
    elif ending == "cancelled":
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    else:
        with pytest.raises(TransientError):
            await running

    ticks = (tmp_path / "ticks").stat().st_size
    await asyncio.sleep(0.2)
    assert (tmp_path / "ticks").stat().st_size == ticks


async def test_a_timeout_does_not_wait_for_a_process_of_another_group(tmp_path):
    command = "echo early; echo broken >&2; setsid sh -c 'echo $$ > escaped; exec sleep 60' & sleep 60"
    started = time.monotonic()
    result = await sandbox_on(LocalSandbox()).exec(command, cwd=str(tmp_path), timeout_s=0.5)
    assert result == ExecResult(124, "early\n", "broken\n")
    assert time.monotonic() - started < 10

    os.kill(int((tmp_path / "escaped").read_text()), signal.SIGKILL)
    await asyncio.sleep(0.1)


async def test_a_sandbox_that_ends_is_not_taken_for_a_command_that_fails():
    local = LocalSandbox()
    assert (await sandbox_on(local).exec("exit 1")).exit_code == 1
    local.running = False
    with pytest.raises(TransientError, match="its lifetime is over"):
        await sandbox_on(local).exec("exit 1")


async def test_a_command_that_fails_does_not_wait_for_a_status_that_never_comes(monkeypatch):
    local = LocalSandbox()
    local.status = aio(asyncio.Event().wait)
    monkeypatch.setattr("minicomb.plugins.sandboxes.modal.LIMIT_S", 0.1)
    async with asyncio.timeout(5):
        with pytest.raises(TransientError):
            await sandbox_on(local).exec("exit 1")


@pytest.mark.parametrize("kind", [InvalidError, NotFoundError])
async def test_an_error_from_a_sandbox_that_has_ended_is_transient(kind):
    local = LocalSandbox(error=kind("Modal does not say why"))
    with pytest.raises(kind):
        await sandbox_on(local).exec("echo x")
    local.running = False
    with pytest.raises(TransientError, match="its lifetime is over"):
        await sandbox_on(local).exec("echo x")


async def test_a_sandbox_that_shuts_down_has_ended_before_its_status_says_so():
    with pytest.raises(SandboxEnded, match="is shutting down"):
        await sandbox_on(LocalSandbox(error=ConflictError("Modal Sandbox is shutting down."))).exec("echo x")


async def test_a_download_from_a_sandbox_that_ends_meanwhile_leaves_the_target_as_it_was(tmp_path):
    # The archive is cut off after its first entry, so it reads as the whole archive of an empty folder.
    (tmp_path / "tar").write_text(f'#!/bin/sh\n{shutil.which("tar")} "$@" | head -c 512\n')
    (tmp_path / "tar").chmod(0o755)
    (tmp_path / "target").mkdir()
    (tmp_path / "target/notes.txt").write_text("robin")
    local = LocalSandbox(path=str(tmp_path))
    local.running = False

    with pytest.raises(TransientError, match="its lifetime is over"):
        await sandbox_on(local).download(str(tmp_path), tmp_path / "target")

    assert (tmp_path / "target/notes.txt").read_text() == "robin"


async def test_an_upload_that_fails_because_the_sandbox_has_ended_is_transient(tmp_path):
    (tmp_path / "file").touch()
    local = LocalSandbox()
    local.running = False
    with pytest.raises(TransientError, match="its lifetime is over"):
        await sandbox_on(local).upload(tmp_path, str(tmp_path / "file"))


async def test_a_command_need_not_read_its_input():
    assert (await sandbox_on(LocalSandbox()).exec("exec <&-; sleep 0.1; exit 3", stdin="x" * 1_000_000)).exit_code == 3


async def test_a_command_with_a_nul_is_refused_and_not_run_in_part(tmp_path):
    with pytest.raises(ValueError, match="NUL"):
        await sandbox_on(LocalSandbox()).exec("touch first\0 second", cwd=str(tmp_path))
    assert not list(tmp_path.iterdir())


async def test_a_character_that_arrives_in_two_pieces_is_put_together():
    pieces: list[str] = []
    result = await sandbox_on(LocalSandbox()).exec("cat", stdin="Größe 🐦", on_output=pieces.append)
    assert "".join(pieces) == result.stdout == "Größe 🐦"


async def test_a_download_keeps_links_that_leave_the_folder_and_hard_links(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    (source / "notes.txt").write_text("robin")
    (source / "same.txt").hardlink_to(source / "notes.txt")
    (source / "python").symlink_to("/usr/bin/python3")

    await sandbox_on(LocalSandbox()).download(str(source), target)

    assert (target / "same.txt").read_text() == "robin"
    assert os.readlink(target / "python") == "/usr/bin/python3"


def member(name: str, kind: bytes = tarfile.REGTYPE, to: str = "") -> tarfile.TarInfo:
    made = tarfile.TarInfo(name)
    made.type, made.linkname = kind, to
    return made


async def test_a_download_of_a_folder_that_does_not_exist_is_a_file_problem(tmp_path):
    with pytest.raises(FileProblem, match="nowhere"):
        await sandbox_on(LocalSandbox()).download(str(tmp_path / "nowhere"), tmp_path / "target")


async def test_a_round_trip_keeps_the_modes_of_folders(tmp_path):
    source, inside, target = tmp_path / "source", tmp_path / "inside", tmp_path / "target"
    modes = {"private": 0o700, "shared": 0o777, "shared/read only": 0o755}
    for name, mode in modes.items():
        (source / name).mkdir(parents=True)
        (source / name).chmod(mode)
        (source / name / "notes.txt").write_text("robin")

    sandbox = sandbox_on(LocalSandbox())
    await sandbox.upload(source, str(inside))
    # The owner must be able to read and remove what a download brings, such as the read-only folders that Go makes.
    (inside / "shared/read only").chmod(0o555)
    await sandbox.download(str(inside), target)

    assert {name: (target / name).stat().st_mode & 0o777 for name in modes} == modes


@pytest.mark.parametrize(
    "members",
    [
        [member("../outside/new")],
        [member("OUTSIDE/new")],
        [member("link", tarfile.SYMTYPE, "OUTSIDE"), member("link/new")],
        [member("link", tarfile.SYMTYPE, "OUTSIDE/new"), member("link")],
        [member("a", tarfile.SYMTYPE, "OUTSIDE"), member("b", tarfile.LNKTYPE, "a"), member("b/new")],
        [member("link", tarfile.SYMTYPE, "OUTSIDE"), member("link/new", tarfile.SYMTYPE, "x")],
        [member("copy", tarfile.LNKTYPE, "OUTSIDE/secret")],
    ],
    ids=["parent", "absolute", "through a link", "onto a link", "hard link", "link in a link", "read outside"],
)
async def test_a_download_neither_writes_nor_reads_outside_its_folder(members, tmp_path):
    outside, target, programs = tmp_path / "outside", tmp_path / "target", tmp_path / "programs"
    for folder in (outside, target, programs):
        folder.mkdir()
    (outside / "secret").write_text("secret")
    with tarfile.open(programs / "archive", "w") as archive:
        for each in members:
            each.name = each.name.replace("OUTSIDE", str(outside))
            each.linkname = each.linkname.replace("OUTSIDE", str(outside))
            archive.addfile(each, io.BytesIO())
    # An agent can replace any program in its sandbox.
    (programs / "tar").write_text(f"#!/bin/sh\ncat {programs}/archive\n")
    (programs / "tar").chmod(0o755)

    try:
        await sandbox_on(LocalSandbox(path=str(programs))).download(str(tmp_path), target)
    except Exception as error:
        assert not isinstance(error, TransientError), "asking again would give the same archive"

    assert [path.name for path in outside.iterdir()] == ["secret"]
    assert not any(path.is_file() and "secret" in path.read_text() for path in target.iterdir())


@pytest.mark.parametrize("host", ["localhost", "10.0.0.1", "::1"])
async def test_a_closed_network_is_not_opened_for_a_host_that_modal_cannot_recognise(host):
    with pytest.raises(SettingsError, match=host):
        await ModalProvider().create(SandboxSpec(image="python:3.12", network=False, reachable=(host,)))


@pytest.mark.parametrize(
    ("failing", "error", "expected"),
    [
        ("image", "it failed", MinicombError),
        ("Dockerfile", "it failed", FileProblem),
        ("Dockerfile", "terminated due to external shut-down", TransientError),
        ("setup", "it failed", TransientError),
    ],
)
async def test_what_did_not_build_decides_whether_to_try_again(failing, error, expected, monkeypatch, tmp_path):
    async def build(_: Any) -> Any:
        return SimpleNamespace(dockerfile_commands=lambda *_, **__: broken)

    async def fail(_: Any) -> Any:
        raise ImageBuildError(error, "im-1")

    # Modal has the end of the log only a little later, and the last line may come first.
    last = "Terminating task due to error: exit status 3"
    logs = ["Unpacked\n", last, f"no such bird: dodo\n{last}"]

    async def log() -> AsyncIterator[Any]:
        yield SimpleNamespace(message=logs.pop(0))

    async def nothing(*_: Any, **__: Any) -> None: ...

    broken = SimpleNamespace(build=aio(fail), logs=SimpleNamespace(tail=aio(log)))
    first = SimpleNamespace(build=aio(build)) if failing == "setup" else broken
    image = SimpleNamespace(entrypoint=lambda _: first)
    monkeypatch.setattr("minicomb.plugins.sandboxes.modal.LATE_S", 0)
    monkeypatch.setattr(modal.App, "lookup", aio(nothing))
    monkeypatch.setattr(modal.Image, "from_registry", lambda _: image)
    monkeypatch.setattr(modal.Image, "from_dockerfile", lambda *_, **__: image)
    (tmp_path / "Dockerfile").touch()

    spec = SandboxSpec(image="python:3.12") if failing == "image" else SandboxSpec(build=tmp_path, setup="exit 3")
    with pytest.raises(MinicombError, match="dodo" if error == "it failed" else error) as caught:
        await ModalProvider().create(spec)
    assert type(caught.value) is expected


@pytest.fixture
def created(monkeypatch) -> tuple[LocalSandbox, asyncio.Event, asyncio.Event]:
    """What Modal creates, an event for when it is asked to, and one that lets it answer."""
    local = LocalSandbox()
    asked, answered = asyncio.Event(), asyncio.Event()

    async def nothing(*_: Any, **__: Any) -> None: ...

    async def create(*_: Any, **__: Any) -> LocalSandbox:
        asked.set()
        await answered.wait()
        return local

    local.wait_until_ready = aio(nothing)
    image = SimpleNamespace(entrypoint=lambda _: image, build=aio(nothing))
    monkeypatch.setattr(modal.App, "lookup", aio(nothing))
    monkeypatch.setattr(modal.Image, "from_registry", lambda _: image)
    monkeypatch.setattr(modal.Sandbox, "create", aio(create))
    return local, asked, answered


@pytest.mark.parametrize("times", [1, 3])
async def test_a_creation_that_is_cancelled_leaves_no_sandbox(times, created):
    local, asked, answered = created
    creating = asyncio.create_task(ModalProvider().create(SandboxSpec(image="python:3.12")))
    await asked.wait()
    for _ in range(times):
        creating.cancel()
        await asyncio.sleep(0.01)
    answered.set()
    with pytest.raises(asyncio.CancelledError):
        await creating
    assert not local.running


async def test_a_cancelled_creation_ends_even_if_modal_does_not_answer(created, monkeypatch):
    local, asked, answered = created
    local.terminate = aio(asyncio.Event().wait)
    monkeypatch.setattr("minicomb.plugins.sandboxes.modal.LIMIT_S", 0.1)
    creating = asyncio.create_task(ModalProvider().create(SandboxSpec(image="python:3.12")))
    await asked.wait()
    creating.cancel()
    answered.set()
    ended, _ = await asyncio.wait({creating}, timeout=2)
    assert ended


async def test_a_save_is_a_folder_that_another_sandbox_starts_with(created, monkeypatch):
    local, _, answered = created
    answered.set()
    mounted, deleted = [], []

    async def snapshot(folder: str, **_: Any) -> Any:
        return SimpleNamespace(object_id=f"im-of{folder}")

    async def mount(folder: str, image: str) -> None:
        if image in deleted:
            raise NotFoundError("it is gone")
        mounted.append((folder, image))

    async def delete(image: str) -> None:
        if image in deleted:
            raise NotFoundError("it is gone")
        deleted.append(image)

    local.snapshot_directory, local.mount_image = aio(snapshot), aio(mount)
    monkeypatch.setattr(modal.Image, "from_id", lambda id: id)
    monkeypatch.setattr(modal.Image, "objects", SimpleNamespace(delete=aio(delete)))
    provider = ModalProvider()

    saved = await sandbox_on(local).save("/mc", 60)
    await provider.create(SandboxSpec(image="python:3.12", saved=saved))
    assert mounted == [("/mc", "im-of/mc")]

    for _ in range(2):
        await provider.forget(saved)
    with pytest.raises(SaveGone, match="it is gone"):
        await provider.create(SandboxSpec(image="python:3.12", saved=saved))
    assert not local.running, "nobody will use it"
