import pytest

from tests.support.world import KEY, KEY_ENV, World


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    """The world outside minicomb, for this test to script. See `tests/support/world.py`."""
    monkeypatch.setenv(KEY_ENV, KEY)
    return World(tmp_path)
