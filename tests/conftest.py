from pathlib import Path

import pytest

from tests.support import box, this_machine
from tests.support.fakes import FakeTrialRunner
from tests.support.world import KEY, KEY_ENV, World


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--part", metavar="K/N", help="run the K-th of N equal parts of the tests, as each job of CI does")


@pytest.hookimpl(trylast=True)  # After `-k` and `-m`, so that the parts of what these leave are equal.
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if (part := config.getoption("part")) is None:
        return
    number, _, parts = part.partition("/")
    if not (number.isdecimal() and parts.isdecimal() and 1 <= int(number) <= int(parts)):
        raise pytest.UsageError(f"--part {part!r}: it is K/N, such as 1/4")
    ours = items[int(number) - 1 :: int(parts)]
    config.hook.pytest_deselected(items=[item for at, item in enumerate(items) if at % int(parts) != int(number) - 1])
    items[:] = ours


def pytest_configure(config: pytest.Config) -> None:
    """Move pytest into a box before any test runs, so that no test can reach another process of this computer."""
    if box.IS_POSSIBLE:
        if capture := config.pluginmanager.getplugin("capturemanager"):
            capture.suspend_global_capture(in_=True)  # Pytest took the output already. This gives it back.
        box.move_pytest()


@pytest.fixture(autouse=True)
def home(tmp_path_factory, monkeypatch) -> Path:
    """The folder with the providers of this machine. It is empty, so that no test depends on the real one."""
    folder = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("MINICOMB_HOME", str(folder))
    return folder


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    """The world outside minicomb, for this test to script. See `tests/support/world.py`."""
    if not this_machine.is_ready():
        pytest.skip("it makes a machine of this computer; `scripts/test.sh` runs it in a container")
    monkeypatch.setenv(KEY_ENV, KEY)
    monkeypatch.setattr("minicomb.harbor._runner_class", lambda: FakeTrialRunner)
    return World(tmp_path)
