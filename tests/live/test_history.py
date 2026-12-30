"""The rules of an item's history, for layers on real machines, and long random work on many of them at once.

MINICOMB_MACHINES says on how many, MINICOMB_SECONDS for how long, and MINICOMB_SEED is the first of their seeds.
"""

import asyncio
import os

import pytest
import pytest_asyncio

from minicomb.protocols import SandboxSpec
from minicomb.settings import load_plugin
from tests.live.needs import CLOUDS, needs
from tests.support.history_rules import *  # noqa: F403
from tests.support.makers import Machines
from tests.support.random_history import work_at_random

layers = pytest.importorskip("minicomb.engine.layers")

SEED = int(os.environ.get("MINICOMB_SEED", 1))
SECONDS = float(os.environ.get("MINICOMB_SECONDS", 120))
MACHINES = int(os.environ.get("MINICOMB_MACHINES", 2))

pytestmark = [pytest.mark.live, pytest.mark.timeout(300), pytest.mark.asyncio(loop_scope="module")]


@pytest_asyncio.fixture(
    scope="module",
    loop_scope="module",
    params=[pytest.param(name, marks=needs(*keys)) for name, keys in CLOUDS.items()],
)
async def maker(request):
    provider = load_plugin("sandbox", request.param, {})
    if not provider.mounts:
        pytest.skip("one of its sandboxes cannot hold all views of an item")
    machines = Machines(
        layers.Layers,
        provider,
        SandboxSpec(image="python:3.12-slim", lifetime_s=SECONDS + 1200),
        own_system=True,
        crash="pkill -9 -f /mc/helper",
    )
    yield machines
    await machines.clean_up()


@pytest.mark.timeout(SECONDS + 600)
async def test_random_work_follows_the_rules(maker, tmp_path):
    async def work(seed: int) -> None:
        (tmp_path / str(seed)).mkdir()
        print(seed, await work_at_random(maker, tmp_path / str(seed), seed, SECONDS), flush=True)

    ended = await asyncio.gather(*(work(SEED + number) for number in range(MACHINES)), return_exceptions=True)
    if errors := [error for error in ended if error]:
        raise BaseExceptionGroup(f"{len(errors)} of {MACHINES} machines broke a rule", errors)
