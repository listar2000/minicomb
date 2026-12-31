import itertools
import os
from pathlib import Path

import pytest

from tests.support import box, this_machine
from tests.support.fakes import FakeTrialRunner
from tests.support.world import KEY, KEY_ENV, World


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--part", metavar="K/N", help="run the K-th of N equal parts of the tests, as each job of CI does")


def in_part(part: str, count: int) -> range:
    """The places of the tests of this part."""
    number, _, parts = part.partition("/")
    if not (number.isdecimal() and parts.isdecimal() and 1 <= int(number) <= int(parts)):
        raise pytest.UsageError(f"--part {part!r}: it is K/N, such as 1/4")
    return range(int(number) - 1, count, int(parts))


@pytest.hookimpl(trylast=True)  # After `-k` and `-m`, so that the parts of what these leave are equal.
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if (part := config.getoption("part")) is not None:
        items.sort(key=is_short)  # So that each part gets as many long ones.
        ours = in_part(part, len(items))
        config.hook.pytest_deselected(items=[item for at, item in enumerate(items) if at not in ours])
        items[:] = [items[at] for at in ours]
    if workers := int(os.environ.get("PYTEST_XDIST_WORKER_COUNT", 0)):
        # Each worker of xdist begins with an equal share of the list, one after the other. So the long tests are at the
        # beginning of the shares, or the others would wait for them at the end.
        long, short = [[item for item in items if is_short(item) == each] for each in (False, True)]
        count, short = len(items), iter(short)
        items.clear()
        for at in range(workers):
            end = len(items) + (count - len(items)) // (workers - at)  # As xdist does it.
            items += long[at::workers]
            items += itertools.islice(short, max(0, end - len(items)))


def is_short(item: pytest.Item) -> bool:
    return item.get_closest_marker("long") is None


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
