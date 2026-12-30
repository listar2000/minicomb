from pathlib import Path

import pytest

from tests.support.world import KEY, KEY_ENV, World


@pytest.fixture(autouse=True)
def home(tmp_path_factory, monkeypatch) -> Path:
    """The folder with the providers of this machine. It is empty, so that no test depends on the real one."""
    folder = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("MINICOMB_HOME", str(folder))
    return folder


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    """The world outside minicomb, for this test to script. See `tests/support/world.py`."""
    monkeypatch.setenv(KEY_ENV, KEY)
    return World(tmp_path)
