"""The rules of an item's history, for layers on a machine. It has to be one that nobody needs afterwards."""

import os

import pytest
import pytest_asyncio

from minicomb.engine.layers import Layers
from minicomb.protocols import SandboxSpec
from tests.support import this_machine
from tests.support.history_rules import *  # noqa: F403
from tests.support.makers import Machines
from tests.support.random_history import work_at_random

pytestmark = [
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.skipif(not this_machine.is_ready(), reason="needs root on a machine that nobody needs afterwards"),
]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def maker(tmp_path_factory):
    machines = Machines(
        Layers,
        this_machine.ThisMachine(tmp_path_factory.mktemp("machines")),
        SandboxSpec(),
        own_system=True,
        crash="pkill -9 -f /mc/helper",
    )
    yield machines
    await machines.stop_all()


SECONDS = float(os.environ.get("MINICOMB_SECONDS", 4))


@pytest.mark.timeout(SECONDS + 200)
async def test_random_work_follows_the_rules(maker, tmp_path):
    print(await work_at_random(maker, tmp_path, int(os.environ.get("MINICOMB_SEED", 1)), SECONDS))
