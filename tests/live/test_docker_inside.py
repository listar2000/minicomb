"""Docker inside a sandbox, which `test_sandbox.py` leaves out because not every provider can do it."""

import pytest

from minicomb.protocols import SandboxSpec
from minicomb.settings import load_plugin
from tests.live.needs import CLOUDS, needs

pytestmark = [pytest.mark.live, pytest.mark.timeout(600)]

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


@pytest.mark.parametrize(
    ("cloud", "options"),
    [
        pytest.param("modal", {"runtime": "vm"}, id="modal", marks=needs(*CLOUDS["modal"])),
        pytest.param("sail", {}, id="sail", marks=needs(*CLOUDS["sail"])),
    ],
)
async def test_containers_in_a_sandbox_can_talk_to_each_other(cloud, options, tmp_path):
    (tmp_path / "Dockerfile").write_text(
        "FROM python:3.12\nRUN apt-get update && apt-get install -y docker.io docker-compose\n"
    )
    files = tmp_path / "files"
    files.mkdir()
    (files / "Dockerfile").write_text("FROM python:3.12-slim\nRUN echo built > /built\n")
    (files / "compose.yaml").write_text(COMPOSE)

    sandbox = await load_plugin("sandbox", cloud, options).create(SandboxSpec(build=tmp_path, lifetime_s=600))
    try:
        await sandbox.upload(files, "/workspace")
        started = await sandbox.exec(
            "dockerd > /tmp/dockerd.log 2>&1 & until docker info; do sleep 0.5; done", timeout_s=60
        )
        assert started.exit_code == 0, (await sandbox.exec("tail /tmp/dockerd.log")).stdout
        result = await sandbox.exec("docker compose up --build --exit-code-from client", cwd="/workspace")
        assert result.exit_code == 0 and "robin" in result.stdout, result.stdout + result.stderr
    finally:
        await sandbox.stop()
