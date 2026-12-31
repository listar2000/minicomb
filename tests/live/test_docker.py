"""What the Docker provider promises beyond `test_sandbox.py`. It needs no keys and costs nothing."""

import asyncio
import contextlib
import os
import subprocess
import time
from dataclasses import replace
from uuid import uuid4

import pytest

from minicomb.engine.files.history import ViewSpec
from minicomb.engine.files.layers import try_machine
from minicomb.engine.files.trees import new_id
from minicomb.errors import FileProblem, SandboxEnded, SaveGone, TransientError
from minicomb.plugins.sandboxes.docker import DockerProvider
from minicomb.protocols import Sandbox, SandboxSpec
from tests.live.needs import lacks_docker
from tests.support.makers import Machines

pytestmark = [
    pytest.mark.live,
    pytest.mark.timeout(300),
    pytest.mark.skipif(lacks_docker(), reason="needs a running Docker"),
]

IMAGE = "python:3.12-slim"


@pytest.fixture
async def sandbox():
    sandbox = await DockerProvider().create(SandboxSpec(image=IMAGE, lifetime_s=300))
    yield sandbox
    await sandbox.stop()


def ours(*listing: str) -> set[str]:
    """The names that minicomb gave to containers or images that are still there."""
    shown = subprocess.run(["docker", *listing], capture_output=True, text=True, check=True)
    return {name for name in shown.stdout.split() if name.startswith("minicomb-")}


def containers() -> set[str]:
    return ours("ps", "--all", "--format", "{{.Names}}")


def volumes() -> set[str]:
    return ours("volume", "ls", "--quiet")


def images() -> set[str]:
    return ours("images", "--format", "{{.Repository}}")


async def test_a_command_that_is_cancelled_at_any_moment_leaves_nothing(sandbox):
    # It may be on its way to Docker, or have ended just now.
    for number in range(40):
        command = f"(setsid bash -c 'while sleep 0.05; do echo {number} >> /tmp/late; done' > /dev/null 2>&1 &)"
        running = asyncio.create_task(sandbox.exec(f"{command}; sleep 0.1"))
        await asyncio.sleep(number * 0.01)
        if running.cancel():
            with pytest.raises(asyncio.CancelledError):
                await running
        else:
            await end_all(sandbox)
        shown = "touch /tmp/late; wc -l < /tmp/late; sleep 0.2; wc -l < /tmp/late; tail -1 /tmp/late"
        first, second, *last = (await sandbox.exec(shown)).stdout.split()
        assert first == second, f"the command {last} goes on"


async def end_all(sandbox: Sandbox) -> None:
    """Docker cannot end one command, so the end of one that is cut off is the end of all."""
    assert (await sandbox.exec("sleep 60", timeout_s=0.1)).exit_code == 124


async def test_a_command_that_is_cut_off_ends_everything_and_keeps_the_files(sandbox):
    other = await DockerProvider().create(SandboxSpec(image=IMAGE, network=False, lifetime_s=300))
    late = "bash -c 'while sleep 0.05; do echo >> /tmp/late; done' > /dev/null 2>&1 < /dev/null &"
    late_twice = "wc -l < /tmp/late; sleep 0.5; wc -l < /tmp/late"
    try:
        for box in (sandbox, other):
            await box.exec(f"echo wren > /tmp/bird; touch /tmp/late; {late} (setsid nohup {late}); (env -i {late})")
        for box, untouched in ((sandbox, other), (other, None), (sandbox, None)):
            await end_all(box)
            before, after = (await box.exec(late_twice)).stdout.split()
            assert before == after, "nothing writes any more"
            assert (await box.exec("cat /tmp/bird")).stdout == "wren\n"
            if untouched:
                before, after = (await untouched.exec(late_twice)).stdout.split()
                assert before != after, "another container goes on"
    finally:
        await other.stop()


@pytest.mark.long
@pytest.mark.timeout(90)
async def test_commands_that_are_cut_off_give_a_container_no_longer_life():
    lifetime_s = 15  # On a slow computer, what happens in it can take ten seconds.
    sandbox = await DockerProvider().create(SandboxSpec(image=IMAGE, lifetime_s=lifetime_s))
    created = time.monotonic()
    try:
        for _ in range(3):
            await asyncio.sleep(1.5)
            await end_all(sandbox)
        await asyncio.gather(end_all(sandbox), sandbox.exec("sleep 60", timeout_s=0.3))
        assert sandbox.id in containers()
        # A new life would have begun after 4.5 seconds or later.
        await asyncio.sleep(created + lifetime_s + 3 - time.monotonic())
        assert sandbox.id not in containers()
        with pytest.raises(SandboxEnded):
            await sandbox.exec("true")
    finally:
        await sandbox.stop()


async def test_links_that_lead_out_of_the_folder_are_copied_as_links(sandbox, tmp_path):
    source, target, outside = tmp_path / "source", tmp_path / "target", tmp_path / "outside"
    source.mkdir()
    outside.mkdir()
    (outside / "kept.txt").write_text("kept")
    links = {"up": "../../outside", "absolute": str(outside), "file": "../outside/kept.txt"}
    for name, to in links.items():
        (source / name).symlink_to(to)
    target.symlink_to(outside)

    await sandbox.upload(source, "/workspace")
    await sandbox.download("/workspace", target)
    assert {path.name: os.readlink(path) for path in target.iterdir()} == links
    assert [path.name for path in outside.iterdir()] == ["kept.txt"]


@pytest.mark.parametrize(
    ("dockerfile", "reason"),
    [
        (f"FROM {IMAGE}\nRUN seq 2000 && echo no such bird: dodo, timeout && exit 3\n", "no such bird: dodo"),
        ("FROM minicomb/dodo\n", "minicomb/dodo"),
    ],
)
async def test_a_dockerfile_that_does_not_build_is_a_problem_that_shows_the_end_of_its_log(
    dockerfile, reason, tmp_path
):
    (tmp_path / "Dockerfile").write_text(dockerfile)
    with pytest.raises(FileProblem, match=reason) as caught:
        await DockerProvider().create(SandboxSpec(build=tmp_path))
    assert len(caught.value.reason) < 5000
    assert "load build definition" not in caught.value.reason, "what Docker did before says nothing"


@pytest.mark.alone
async def test_the_images_that_were_built_for_a_sandbox_are_removed_with_it(tmp_path):
    (tmp_path / "Dockerfile").write_text(f"FROM {IMAGE}\nRUN echo wren > /bird\n")
    before = images()
    spec = SandboxSpec(build=tmp_path, setup="echo robin > /other-bird", lifetime_s=120)
    sandbox = await DockerProvider().create(spec)
    assert images() - before
    await sandbox.stop()
    assert images() == before


@pytest.mark.alone
async def test_no_container_is_left_when_creating_it_is_cancelled(tmp_path):
    (tmp_path / "Dockerfile").write_text(f"FROM {IMAGE}\nRUN echo robin > /bird\n")
    before = containers()
    for wait_s in (0.01, 0.1, 0.2, 0.4, 0.6, 0.8, 1, 1.5):
        for spec in (SandboxSpec(image=IMAGE, lifetime_s=120), SandboxSpec(build=tmp_path, lifetime_s=120)):
            creating = asyncio.create_task(DockerProvider().create(spec))
            await asyncio.sleep(wait_s)
            if creating.cancel():
                with pytest.raises(asyncio.CancelledError):
                    await creating
            else:
                await creating.result().stop()
    await asyncio.sleep(3)
    assert containers() <= before


@pytest.mark.parametrize("network", [True, False])
async def test_each_view_in_a_container_has_its_own_limits_and_the_network_of_its_sandbox(tmp_path, network):
    spec = SandboxSpec(image=IMAGE, memory_mb=512, network=network, lifetime_s=600)
    machines = Machines(DockerProvider(), spec)
    try:
        history = await machines.make(tmp_path / "record")
        at = await history.begin(None, new_id())
        greedy, other = await history.open(at, ViewSpec()), await history.open(at, ViewSpec())
        await other.exec("sleep 1000 > /dev/null 2>&1 & echo $! > /tmp/other")
        for _ in range(2):
            ended = await greedy.exec("sleep 9 & python3 -c 'bytearray(1 << 30)'; echo $?; kill $! && echo lives")
            assert ended.stdout.split() == ["137", "lives"]
            await greedy.commit(new_id())
        assert (await other.exec("kill $(cat /tmp/other)")).exit_code == 0
        started = (
            'import subprocess, threading; threading.Thread(target=print).start(); subprocess.run(["true"], check=True)'
        )
        assert (await other.exec(f"python3 -c '{started}'")).exit_code == 0, "threads and programs start"
        reached = await other.exec("timeout 10 bash -c '</dev/tcp/pypi.org/443'")
        assert (reached.exit_code == 0) is network, reached.stderr
        if not network:
            assert (await other.exec("timeout 5 bash -c '</dev/tcp/1.1.1.1/443'")).exit_code, "it needs no name"
        hidden = await other.exec("for name in /mc /mc.shown /mc.helper; do [ ! -e $name ] || echo $name; done")
        assert (hidden.exit_code, hidden.stdout) == (0, ""), "it could read what others did"
        writable = await other.exec("awk '$3 ~ /^cgroup/ && $4 !~ /^ro/' /proc/mounts")
        assert (writable.exit_code, writable.stdout) == (0, ""), "it could change its own limits"
        groups = await history.views.machine.exec("cut -d : -f 3 /proc/1/cgroup")
        assert {*groups.stdout.split()} in ({"/"}, {"/first"}, {"/", "/first"}), (
            "it would see the control groups of this computer"
        )
        await history.close()
    finally:
        await machines.stop_all()


@pytest.mark.alone
async def test_a_save_can_be_read_during_a_run_and_only_one_container_writes_to_it():
    """`minicomb export` may come in the middle of a run. What the first container has may not change under it."""
    before = containers(), volumes()
    provider, spec = DockerProvider(), SandboxSpec(image=IMAGE, lifetime_s=300, kept="/mc")
    show = "cd /mc; cat safe.json data/*; ls"
    first = await provider.create(spec)
    try:
        await first.exec("cd /mc; mkdir data commits; echo safe > safe.json; echo wren > data/bird")
        saved = await first.save("/mc", keep_s=600)
        with pytest.raises(TransientError, match="another container"):
            await provider.create(replace(spec, saved=saved))
        second = await provider.create(replace(spec, saved=saved, kept=None))
        assert not (await first.exec("echo robin > /mc/data/other")).exit_code, "whoever came late did not end it"
        said = (await second.exec(show)).stdout.split()
        assert said == ["safe", "wren", "robin", "commits", "data", "safe.json", "until"]
        assert (await second.exec("rm /mc/data/bird")).exit_code, "it could change what the first one has"
        await first.stop()
        first = await provider.create(replace(spec, saved=saved))  # An `export` holds up no run.
        assert "robin" in (await first.exec(show)).stdout
        await second.stop()
    finally:
        await first.stop()
    await provider.forget(saved)
    with pytest.raises(SaveGone):
        await provider.create(replace(spec, saved=saved, kept=None))
    assert (containers(), volumes()) == before


@pytest.mark.alone
async def test_a_volume_is_removed_when_its_own_last_save_has_expired():
    """A later run does that. It belongs to somebody, so it stays when anything about it is in doubt."""
    before, now = (containers(), volumes()), int(time.time())
    kept = {"later": now + 600, "unknown": "soon", "written": now - 1, "read": now - 1}
    made = {name: f"minicomb-{uuid4().hex}" for name in ("expired", "other", *kept)}
    for name, volume in made.items():
        await docker("volume", "create", "--label", f"minicomb.save={now - 60}", volume)
        until = kept.get(name, now - 1)
        await docker("run", "--rm", "--volume", f"{volume}:/mc", IMAGE, "sh", "-c", f"echo {until} > /mc/until")
    spec = SandboxSpec(image=IMAGE, lifetime_s=300)
    saved = {name: f"{volume}:/mc" for name, volume in made.items()}
    sandboxes = [
        await DockerProvider().create(replace(spec, saved=saved["written"], kept="/mc")),
        await DockerProvider().create(replace(spec, saved=saved["read"])),
        *[await DockerProvider().create(replace(spec, kept="/mc")) for _ in range(2)],
    ]
    try:
        for sandbox in sandboxes[2:]:
            saved[sandbox.id] = f"{sandbox.id}:/mc"
        await asyncio.gather(*(sandbox.save("/mc", keep_s=30) for sandbox in sandboxes[2:]))
        gone = {made["expired"], made["other"]}
        assert volumes() - before[1] == {save.partition(":")[0] for save in saved.values()} - gone
    finally:
        for sandbox in sandboxes:
            await sandbox.stop()
        for save in saved.values():
            await DockerProvider().forget(save)
    assert (containers(), volumes()) == before


@pytest.mark.alone
@pytest.mark.parametrize("wait_s", [0.5, 1.5, 3, None])
async def test_the_trial_before_a_run_leaves_nothing_also_when_it_is_cancelled(wait_s):
    before = containers(), volumes()
    trying = asyncio.create_task(try_machine(DockerProvider(), SandboxSpec(image=IMAGE, lifetime_s=300)))
    if wait_s:
        await asyncio.sleep(wait_s)
        trying.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await trying
    assert (containers(), volumes()) == before


async def docker(*command: str) -> None:
    process = await asyncio.create_subprocess_exec("docker", *command, stdout=subprocess.DEVNULL)
    assert not await process.wait()
