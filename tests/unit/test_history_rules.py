"""The rules of an item's history, for the implementation that can do without a real sandbox."""

import pytest
import pytest_asyncio

from minicomb.protocols import SandboxSpec
from tests.support import fakes
from tests.support.history_rules import *  # noqa: F403
from tests.support.makers import Machines
from tests.support.world import World

copies = pytest.importorskip("minicomb.engine.copies")
pytestmark = pytest.mark.asyncio(loop_scope="module")


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def maker(tmp_path_factory):
    World(tmp_path_factory.mktemp("world"))
    return Machines(copies.Copies, fakes.FakeSandboxProvider(), SandboxSpec(), own_system=False)
