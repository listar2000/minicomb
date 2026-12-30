"""The rules of an item's history, for layers on a machine. The machine is on this computer, so these need root."""

import pytest
import pytest_asyncio

from minicomb.engine.layers import Layers
from minicomb.protocols import SandboxSpec
from tests.support import local_machines
from tests.support.history_rules import *  # noqa: F403
from tests.support.makers import Machines

pytestmark = [
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.skipif(not local_machines.is_possible(), reason="needs root on a Linux with control groups"),
]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def maker(tmp_path_factory):
    machines = Machines(
        Layers,
        local_machines.LocalMachines(tmp_path_factory.mktemp("machines")),
        SandboxSpec(),
        own_system=True,
        crash="pkill -9 -f /mc/helper",
    )
    yield machines
    await machines.stop_all()
