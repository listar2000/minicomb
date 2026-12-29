"""Fixtures for the unit tests."""

import importlib
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType

import pytest

EXAMPLES = Path(__file__).parents[2] / "examples"


@pytest.fixture
def load_example(monkeypatch) -> Iterator[Callable[[str], ModuleType]]:
    """`load_example("cloud-task-sourcing")` imports the `pipeline.py` in that folder of `examples/`.

    Every example has a `pipeline.py`, and Python keeps the first module of a name. So after the test, it forgets those
    of the example.
    """

    def load(name: str) -> ModuleType:
        monkeypatch.syspath_prepend(EXAMPLES / name)
        return importlib.import_module("pipeline")

    yield load
    for name, module in list(sys.modules.items()):
        if (file := getattr(module, "__file__", None)) and Path(file).is_relative_to(EXAMPLES):
            del sys.modules[name]
