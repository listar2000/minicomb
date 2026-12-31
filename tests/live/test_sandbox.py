"""What every sandbox provider has to do. To check your own, set `MINICOMB_LIVE_SANDBOX=my_package.module:Provider`."""

import asyncio
import os
import subprocess
import time
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest

from minicomb.errors import FileProblem, SettingsError, TransientError
from minicomb.protocols import Sandbox, SandboxProvider, SandboxSpec

pytestmark = [pytest.mark.live, pytest.mark.timeout(600)]

IMAGE = "python:3.12-slim"


@pytest.fixture
async def sandbox(provider: SandboxProvider) -> AsyncIterator[Sandbox]:
    sandbox = await provider.create(SandboxSpec(image=IMAGE, env={"COLOUR": "red"}, lifetime_s=600))
    yield sandbox
    await sandbox.stop()


async def test_a_command_runs_in_bash_and_gives_its_output_and_exit_code(sandbox):
    result = await sandbox.exec("words=(one two); echo ${words[1]}; echo broken >&2; exit 37")
    assert (result.exit_code, result.stdout, result.stderr) == (37, "two\n", "broken\n")

    long = await sandbox.exec("seq 1 300000")
    assert long.stdout.splitlines() == [str(n) for n in range(1, 300_001)], "no output is lost"


async def test_a_command_gets_its_folder_environment_and_input(sandbox):
    result = await sandbox.exec(
        "pwd; echo $COLOUR $SIZE; cat", cwd="/usr/lib", env={"SIZE": "it's $big"}, stdin="Größe\nlast line"
    )
    assert result.stdout == "/usr/lib\nred it's $big\nGröße\nlast line"

    assert (await sandbox.exec("cat")).stdout == "", "without input, a command does not wait for any"


async def test_a_command_that_takes_too_long_is_killed_and_gives_124(sandbox):
    started = time.monotonic()
    result = await sandbox.exec("echo early; sleep 8; touch /tmp/late", timeout_s=2)
    assert result.exit_code == 124
    assert "early" in result.stdout
    assert time.monotonic() - started < 8

    assert (await sandbox.exec("sleep 8; ls /tmp/late")).exit_code != 0, "the command went on after its timeout"


@pytest.mark.parametrize("how", ["timeout", "cancel"])
async def test_whatever_a_command_started_is_gone_when_it_was_cut_off(sandbox, how):
    # In the background, in a session of its own, with another environment, as `sudo` gives it, and with all of these.
    late = "bash -c 'while sleep 0.1; do echo >> /tmp/late; done'"
    hidden = f"(env -i setsid nohup {late} > /dev/null 2>&1 < /dev/null &)"
    command = f"{late} & (setsid {late} &); {hidden}; sleep 0.5; echo started; exec env -i {late}"
    if how == "timeout":
        cut_off = await sandbox.exec(command, timeout_s=4)
        assert (cut_off.exit_code, cut_off.stdout) == (124, "started\n")
    else:
        started = asyncio.Event()
        running = asyncio.create_task(sandbox.exec(command, on_output=lambda _: started.set()))
        await asyncio.wait_for(started.wait(), 30)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    first, second = (await sandbox.exec("wc -l < /tmp/late; sleep 1; wc -l < /tmp/late")).stdout.split()
    assert int(first) > 0
    assert first == second, "something still writes"


async def test_commands_that_ended_leave_no_control_groups_behind(sandbox):
    count = "find /sys/fs/cgroup -type d | wc -l"
    before = (await sandbox.exec(count)).stdout
    for _ in range(5):
        await sandbox.exec("true")
    await asyncio.sleep(1)
    assert (await sandbox.exec(count)).stdout == before


async def test_a_process_left_in_the_background_does_not_hold_up_the_call(sandbox):
    started = time.monotonic()
    result = await sandbox.exec("sleep 60 & seq 1 300000; exit 3")
    assert (result.exit_code, result.stdout.splitlines()[-1]) == (3, "300000")
    assert time.monotonic() - started < 15


async def test_output_arrives_while_the_command_runs(sandbox):
    first = asyncio.Event()
    pieces: list[str] = []

    def on_output(text: str) -> None:
        pieces.append(text)
        if "first" in "".join(pieces):
            first.set()

    command = "echo first; for n in $(seq 300); do [ -e /tmp/go ] && echo second && exit 0; sleep 0.1; done; exit 1"
    running = asyncio.create_task(sandbox.exec(command, on_output=on_output))
    await asyncio.wait_for(first.wait(), 25)
    await sandbox.exec("touch /tmp/go")

    result = await running
    assert result.exit_code == 0
    assert "".join(pieces) == result.stdout == "first\nsecond\n"


async def test_an_output_arrives_whole_while_the_sandbox_is_saved(provider):
    if not provider.saves:
        pytest.skip("it does not save")
    sandbox = await provider.create(SandboxSpec(image=IMAGE, lifetime_s=600, kept="/tmp"))
    try:
        saved = await check_an_output_while_it_is_saved(provider, sandbox)
    finally:
        await sandbox.stop()
    await provider.forget(saved)  # Docker keeps a volume as long as a container has it.


async def check_an_output_while_it_is_saved(provider, sandbox) -> str:
    pieces: list[str] = []
    running = asyncio.create_task(
        sandbox.exec("for _ in {1..100}; do seq 1 30000; sleep 0.1; done", on_output=pieces.append)
    )
    while not pieces:
        await asyncio.sleep(0.1)
    for _ in range(5):
        await provider.forget(saved := await sandbox.save("/tmp", keep_s=600))
    assert not running.done()

    whole = "".join(f"{n}\n" for n in range(1, 30_001)) * 100
    result = await running
    assert result.exit_code == 0
    assert result.stdout == whole
    assert "".join(pieces) == whole
    return saved


def listing(folder: Path) -> dict[str, tuple[str, object]]:
    """Everything in a folder: links with their targets, folders with their modes, and files with modes and contents."""
    found: dict[str, tuple[str, object]] = {}
    for path in folder.rglob("*"):
        name = path.relative_to(folder).as_posix()
        if path.is_symlink():
            found[name] = ("link", os.readlink(path))
        elif path.is_dir():
            found[name] = ("folder", oct(path.stat().st_mode & 0o777))
        else:
            found[name] = (oct(path.stat().st_mode & 0o777), path.read_bytes())
    return found


async def test_upload_and_download_make_the_folders_equal(sandbox, tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    for name, content in {
        "run.sh": b"echo hi\n",
        "a folder/Größe.txt": b"text",
        "deep/er/data.bin": bytes(range(256)) * 1000,
        "removed.txt": b"gone after the first upload",
    }.items():
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_bytes(content)
    (source / "run.sh").chmod(0o755)
    (source / "deep/er/data.bin").chmod(0o600)
    (source / "empty").mkdir()
    (source / "empty").chmod(0o777)
    (source / "a folder").chmod(0o700)
    (source / "link.sh").symlink_to("run.sh")
    (source / "dangling").symlink_to("nowhere")
    (source / "folder-link").symlink_to("deep/er")

    await sandbox.upload(source, "/workspace")
    await sandbox.exec("echo stray > stray.txt; mkdir strays; echo more > strays/more.txt", cwd="/workspace")
    (source / "removed.txt").unlink()
    await sandbox.upload(source, "/workspace")

    inside = await sandbox.exec("./link.sh; cat 'a folder/Größe.txt'; ls | sort | tr '\\n' ' '", cwd="/workspace")
    assert inside.stdout == "hi\ntexta folder dangling deep empty folder-link link.sh run.sh "

    target.mkdir()
    (target / "stale.txt").write_text("not in the sandbox")
    await sandbox.download("/workspace", target)
    assert listing(target) == listing(source)


async def test_a_download_of_a_folder_that_does_not_exist_is_a_file_problem(sandbox, tmp_path):
    with pytest.raises(FileProblem, match="/nowhere"):
        await sandbox.download("/nowhere", tmp_path / "target")


async def test_a_sandbox_that_has_ended_is_a_transient_error(provider, tmp_path):
    sandbox = await provider.create(SandboxSpec(image=IMAGE, lifetime_s=10))
    try:
        for command in ("sleep 60", "echo hi"):
            with pytest.raises(TransientError):
                await sandbox.exec(command)
        with pytest.raises(TransientError):
            await sandbox.upload(tmp_path, "/workspace")
        with pytest.raises(TransientError):
            await sandbox.download("/etc", tmp_path / "target")
    finally:
        await sandbox.stop()


async def test_commands_run_as_root_whatever_user_the_image_names(provider, tmp_path):
    (tmp_path / "Dockerfile").write_text(f"FROM {IMAGE}\nUSER nobody\n")
    sandbox = await provider.create(SandboxSpec(build=tmp_path, lifetime_s=300))
    try:
        assert (await sandbox.exec("id -u")).stdout == "0\n"
    finally:
        await sandbox.stop()


async def test_the_network_can_be_turned_off(provider):
    for network in (True, False):
        sandbox = await provider.create(SandboxSpec(image=IMAGE, network=network, lifetime_s=300))
        try:
            reached = await sandbox.exec("timeout 10 bash -c '</dev/tcp/1.1.1.1/443'")
            assert (reached.exit_code == 0) is network
        finally:
            await sandbox.stop()


CONNECT = """
import socket, ssl, sys
host = sys.argv[1]
ssl.create_default_context().wrap_socket(socket.create_connection((host, 443), 10), server_hostname=host)
"""


@pytest.mark.parametrize("network", [True, False])
async def test_one_host_can_be_reached_also_without_a_network(provider, network):
    try:
        sandbox = await provider.create(
            SandboxSpec(image=IMAGE, network=network, reachable=("pypi.org",), lifetime_s=300)
        )
    except SettingsError as error:
        assert not network
        pytest.skip(f"this provider cannot do that: {error}")
    try:
        for host, reached in {"pypi.org": True, "example.com": network, "1.1.1.1": network}.items():
            result = await sandbox.exec(f"python - {host}", stdin=CONNECT)
            assert (result.exit_code == 0) is reached, f"{host}: {result.stderr}"
    finally:
        await sandbox.stop()


async def test_a_setup_runs_once_for_all_sandboxes_with_the_same_image(provider, tmp_path):
    (tmp_path / "Dockerfile").write_text(f"FROM {IMAGE}\nRUN echo wren > /bird\nUSER nobody\n")
    setup = f"""
        # {uuid4()}, so that no earlier run of this test has left a result.
        set -e
        words=(it\\'s "$(id -u)" "[$COLOUR]")
        timeout 10 bash -c '</dev/tcp/1.1.1.1/443'
        echo "$(cat /bird) ${{words[*]}} Größe" > /srv/result.txt
        date +%s%N > /srv/time.txt
    """
    spec = SandboxSpec(build=tmp_path, setup=setup, network=False, env={"COLOUR": "red"}, lifetime_s=300)

    async def result() -> list[str]:
        sandbox = await provider.create(spec)
        try:
            return (await sandbox.exec("cat /srv/result.txt /srv/time.txt")).stdout.splitlines()
        finally:
            await sandbox.stop()

    both = await asyncio.gather(result(), result())
    later = await result()
    assert {line for line, _ in (*both, later)} == {"wren it's 0 [] Größe"}
    assert later in both


async def test_a_setup_that_fails_is_a_transient_error_with_the_end_of_its_log(provider):
    setup = f": {'x' * 10_000}\nseq 2000\necho no such bird: dodo >&2\nexit 3\n"
    with pytest.raises(TransientError, match="no such bird: dodo"):
        await provider.create(SandboxSpec(image=IMAGE, setup=setup, lifetime_s=300))


async def test_a_sandbox_is_built_from_a_dockerfile(provider, tmp_path):
    (tmp_path / "words.txt").write_text("rain\n")
    (tmp_path / "Dockerfile").write_text(
        f"FROM {IMAGE}\nCOPY words.txt /srv/words.txt\nRUN tr a-z A-Z < /srv/words.txt > /srv/built.txt\n"
    )
    sandbox = await provider.create(SandboxSpec(build=tmp_path, lifetime_s=300))
    try:
        assert (await sandbox.exec("cat /srv/words.txt /srv/built.txt")).stdout == "rain\nRAIN\n"
    finally:
        await sandbox.stop()


async def existing(use: str) -> set[str]:
    """The IDs of the sandboxes that the platform has now."""
    if use == "docker":
        shown = subprocess.run(["docker", "ps", "--all", "--quiet", "--no-trunc"], capture_output=True, text=True)
        return set(shown.stdout.split())
    if use == "modal":
        import modal

        app = await modal.App.lookup.aio("minicomb", create_if_missing=True)
        return {sandbox.object_id async for sandbox in modal.Sandbox.list.aio(app_id=app.app_id)}
    if use == "sail":
        import sail

        app = await sail.App.find.aio("minicomb", mint_if_missing=True)
        return {box.sailbox_id for box in await sail.Sailbox.list.aio(app_id=app.id, statuses=["creating", "running"])}
    pytest.skip(f"this test cannot list the sandboxes of {use}")


async def test_no_sandbox_is_left_behind_even_if_nobody_stops_it(use, provider):
    before = await existing(use)
    stopped = await provider.create(SandboxSpec(image=IMAGE, lifetime_s=300))
    await provider.create(SandboxSpec(image=IMAGE, lifetime_s=20))
    # Use an account in which nothing else starts sandboxes meanwhile, because these would count as ours.
    created = await existing(use) - before
    assert len(created) >= 2

    await stopped.stop()
    await stopped.stop()

    limit = time.monotonic() + 120
    while left := await existing(use) & created:
        assert time.monotonic() < limit, f"still there: {left}"
        await asyncio.sleep(2)
