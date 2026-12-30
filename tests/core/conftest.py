"""The core suite holds for both kinds of history, so each test with a `world` runs once for either. On a computer that
nobody needs afterwards, it runs once more on real layers."""

import pytest

from tests.support import this_machine
from tests.support.world import World


@pytest.fixture(params=["copies", "machine", *(["layers"] if this_machine.is_ready() else [])])
def world(world, request, monkeypatch) -> World:
    """The world outside minicomb. In that of `machine`, each item keeps its history on a machine that can get lost."""
    world.history = request.param
    if world.history == "machine":
        from tests.support.machine import history_for  # It needs the engine, which some of these tests do not.

        monkeypatch.setattr("minicomb.engine.item.history_for", history_for)
    return world
