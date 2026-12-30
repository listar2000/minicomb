"""The rules of an item's history, for the implementation that can do without a real sandbox."""

import os

import pytest
import pytest_asyncio

from minicomb.protocols import SandboxSpec
from tests.support import fakes
from tests.support.history_rules import *  # noqa: F403
from tests.support.makers import Machines
from tests.support.random_history import work_at_random
from tests.support.world import World

copies = pytest.importorskip("minicomb.engine.copies")
pytestmark = pytest.mark.asyncio(loop_scope="module")

SEED = int(os.environ.get("MINICOMB_SEED", 1))
SECONDS = float(os.environ.get("MINICOMB_SECONDS", 4))


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def maker(tmp_path_factory):
    World(tmp_path_factory.mktemp("world"))
    return Machines(copies.Copies, fakes.FakeSandboxProvider(), SandboxSpec(), own_system=False)


@pytest.mark.timeout(SECONDS + 200)
async def test_random_work_follows_the_rules(maker, tmp_path):
    """With another MINICOMB_SEED and more MINICOMB_SECONDS, it looks further. tests/live does the same for long."""
    print(await work_at_random(maker, tmp_path, SEED, SECONDS))
