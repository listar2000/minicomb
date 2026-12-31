"""The core suite holds for both kinds of history. That on a machine needs a computer that nobody needs afterwards."""

import pytest

from tests.support import this_machine
from tests.support.world import World


@pytest.fixture(params=["copies", *(["layers"] if this_machine.is_ready() else [])])
def world(world, request) -> World:
    """The world outside minicomb. In that of `layers`, each item keeps its history on a machine that can get lost."""
    world.history = request.param
    return world
