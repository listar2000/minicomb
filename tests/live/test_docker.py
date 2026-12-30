"""What the Docker provider promises beyond `test_sandbox.py`. It needs no keys and costs nothing."""

import asyncio
import os
import shutil
import subprocess

import pytest

from minicomb.errors import FileProblem, SandboxEnded
from minicomb.plugins.sandboxes.docker import DockerProvider
from minicomb.protocols import SandboxSpec

pytestmark = [
    pytest.mark.live,
    pytest.mark.timeout(300),
    pytest.mark.skipif(
        not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True).returncode != 0,
        reason="needs a running Docker",
    ),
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


def images() -> set[str]:
    return ours("images", "--format", "{{.Repository}}")


@pytest.mark.parametrize("how", ["timeout", "cancel"])
async def test_whatever_a_command_started_is_gone_when_it_was_cut_off(sandbox, how):
    late = "bash -c 'while sleep 0.05; do echo >> /tmp/late; done'"
    hidden = f"(env -i setsid nohup {late} > /dev/null 2>&1 < /dev/null &)"
    command = f"{late} & (setsid {late} &); {hidden}; export -n PATH; sleep 0.5; echo started; {late}"
    if how == "timeout":
        cut_off = await sandbox.exec(command, timeout_s=2)
        assert (cut_off.exit_code, cut_off.stdout) == (124, "started\n")
    else:
        started = asyncio.Event()
        running = asyncio.create_task(sandbox.exec(command, on_output=lambda _: started.set()))
        await asyncio.wait_for(started.wait(), 20)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    first, second = (await sandbox.exec("wc -l < /tmp/late; sleep 0.5; wc -l < /tmp/late")).stdout.split()
    assert int(first) > 0
    assert first == second, "something still writes"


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
            await sandbox.restart()
        shown = "touch /tmp/late; wc -l < /tmp/late; sleep 0.2; wc -l < /tmp/late; tail -1 /tmp/late"
        first, second, *last = (await sandbox.exec(shown)).stdout.split()
        assert first == second, f"the command {last} goes on"


async def test_a_restart_ends_everything_and_keeps_the_files(sandbox):
    other = await DockerProvider().create(SandboxSpec(image=IMAGE, network=False, lifetime_s=300))
    late = "bash -c 'while sleep 0.05; do echo >> /tmp/late; done' > /dev/null 2>&1 < /dev/null &"
    late_twice = "wc -l < /tmp/late; sleep 0.5; wc -l < /tmp/late"
    try:
        for box in (sandbox, other):
            await box.exec(f"echo wren > /tmp/bird; {late} (setsid nohup {late}); (env -i {late})")
        for box, untouched in ((sandbox, other), (other, None), (sandbox, None)):
            await box.restart()
            before, after = (await box.exec(late_twice)).stdout.split()
            assert before == after, "nothing writes any more"
            assert (await box.exec("cat /tmp/bird")).stdout == "wren\n"
            if untouched:
                before, after = (await untouched.exec(late_twice)).stdout.split()
                assert before != after, "another container goes on"
    finally:
        await other.stop()


async def test_restarts_give_a_container_no_longer_life():
    sandbox = await DockerProvider().create(SandboxSpec(image=IMAGE, lifetime_s=8))
    try:
        for _ in range(3):
            await asyncio.sleep(1.5)
            await sandbox.restart()
        await asyncio.gather(sandbox.restart(), sandbox.exec("sleep 60", timeout_s=0.3))
        assert sandbox.id in containers()
        await asyncio.sleep(6)
        assert sandbox.id not in containers()
        with pytest.raises(SandboxEnded):
            await sandbox.restart()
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


async def test_a_dockerfile_that_does_not_build_is_a_problem_that_shows_the_end_of_its_log(tmp_path):
    (tmp_path / "Dockerfile").write_text(f"FROM {IMAGE}\nRUN seq 2000 && echo no such bird: dodo, timeout && exit 3\n")
    with pytest.raises(FileProblem, match="no such bird: dodo") as caught:
        await DockerProvider().create(SandboxSpec(build=tmp_path))
    assert len(caught.value.reason) < 5000


async def test_the_images_that_were_built_for_a_sandbox_are_removed_with_it(tmp_path):
    (tmp_path / "Dockerfile").write_text(f"FROM {IMAGE}\nRUN echo wren > /bird\n")
    before = images()
    spec = SandboxSpec(build=tmp_path, setup="echo robin > /other-bird", lifetime_s=120)
    sandbox = await DockerProvider().create(spec)
    assert images() - before
    await sandbox.stop()
    assert images() == before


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
