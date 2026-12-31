"""Docker inside a sandbox and in the view of an agent, which not every provider can do."""

from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from minicomb.engine.history import ViewSpec
from minicomb.engine.layers import Layers
from minicomb.engine.trees import new_id
from minicomb.protocols import ExecResult, SandboxSpec
from minicomb.settings import load_plugin
from tests.live.needs import CLOUDS, needs
from tests.support.makers import Machines

pytestmark = [
    pytest.mark.live,
    pytest.mark.timeout(600),
    pytest.mark.parametrize("cloud", [pytest.param(name, marks=needs(*keys)) for name, keys in CLOUDS.items()]),
]

COMPOSE = """
services:
  server:
    build: .
    privileged: true
    command: sh -c "mount -t tmpfs none /mnt && echo robin > /mnt/bird && python -m http.server --directory /mnt"
  client:
    build: .
    depends_on: [server]
    command: sh -c "sleep 3; python -c 'import urllib.request as u; print(u.urlopen(\\"http://server:8000/bird\\").read())'"
"""


def write_files(folder: Path) -> SandboxSpec:
    """What Docker is to build, in `files`. Return a sandbox that has Docker."""
    (folder / "Dockerfile").write_text(
        "FROM python:3.12\nRUN apt-get update && apt-get install -y docker.io docker-compose\n"
    )
    files = folder / "files"
    files.mkdir()
    (files / "Dockerfile").write_text("FROM python:3.12-slim\nRUN echo built > /built\n")
    (files / "compose.yaml").write_text(COMPOSE)
    return SandboxSpec(build=folder, lifetime_s=600)


async def start_docker(run: Callable[..., Awaitable[ExecResult]]) -> None:
    started = await run("dockerd > /tmp/dockerd.log 2>&1 & until docker info; do sleep 0.5; done", timeout_s=60)
    assert started.exit_code == 0, (await run("tail /tmp/dockerd.log")).stdout


async def test_containers_in_a_sandbox_can_talk_to_each_other(cloud, tmp_path):
    sandbox = await load_plugin("sandbox", cloud, {}).create(write_files(tmp_path))
    try:
        await sandbox.upload(tmp_path / "files", "/workspace")
        await start_docker(sandbox.exec)
        result = await sandbox.exec("docker compose up --build --exit-code-from client", cwd="/workspace")
        assert result.exit_code == 0 and "robin" in result.stdout, result.stdout + result.stderr
    finally:
        await sandbox.stop()


async def test_an_agent_that_is_privileged_can_use_docker(cloud, tmp_path):
    """Its containers end with the reply, its images stay, and other views go on."""
    provider = load_plugin("sandbox", cloud, {})
    machines = Machines(Layers, provider, write_files(tmp_path), own_system=True)
    try:
        history = await machines.make(tmp_path / "record")
        at = await history.begin(tmp_path / "files", new_id())
        view, other = await history.open(at, ViewSpec(privileged=True)), await history.open(at, ViewSpec())
        await other.exec("sleep 1000 > /dev/null 2>&1 &")
        await start_docker(view.exec)
        result = await view.exec("docker compose up --build --exit-code-from client; docker compose up --detach")
        assert "robin" in result.stdout, result.stdout + result.stderr
        await view.commit(new_id())
        left = (await history.views.machine.exec("ps -e -o args")).stdout
        assert "http.server" not in left and "dockerd" not in left, "a container outlived the reply"
        await start_docker(view.exec)
        assert (await view.exec("docker run --rm workspace-server cat /built")).stdout == "built\n"
        assert (await other.exec("pgrep -c sleep")).stdout.strip() >= "1"
        await history.close()
    finally:
        await machines.stop_all()
