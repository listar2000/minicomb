"""What the Modal provider promises beyond `test_sandbox.py`."""

import pytest

from minicomb.plugins.sandboxes.modal import ModalProvider
from minicomb.protocols import SandboxSpec
from tests.live.needs import MODAL_KEYS, needs

pytestmark = [pytest.mark.live, pytest.mark.timeout(600), needs(*MODAL_KEYS)]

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


async def test_a_virtual_machine_can_run_containers_that_talk_to_each_other(tmp_path):
    (tmp_path / "Dockerfile").write_text(
        "FROM python:3.12\nRUN apt-get update && apt-get install -y docker.io docker-compose\n"
    )
    files = tmp_path / "files"
    files.mkdir()
    (files / "Dockerfile").write_text("FROM python:3.12-slim\nRUN echo built > /built\n")
    (files / "compose.yaml").write_text(COMPOSE)

    sandbox = await ModalProvider(runtime="vm").create(SandboxSpec(build=tmp_path, lifetime_s=600))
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
