"""The sandbox providers that the live tests use."""

import os
import shutil
import subprocess

import pytest

from minicomb.protocols import SandboxProvider
from minicomb.settings import load_plugin
from tests.live.needs import CLOUDS, missing

OWN = os.environ.get("MINICOMB_LIVE_SANDBOX")


@pytest.fixture(scope="session", params=["docker", *CLOUDS, *([OWN] if OWN else [])])
def use(request: pytest.FixtureRequest) -> str:
    if request.param == "docker" and (
        not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True).returncode
    ):
        pytest.skip("needs a running Docker")
    if reason := missing(*CLOUDS.get(request.param, ())):
        pytest.skip(reason)
    return request.param


@pytest.fixture
def provider(use: str) -> SandboxProvider:
    return load_plugin("sandbox", use, {})
