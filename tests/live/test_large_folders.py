"""Large folders, and many agents at once, on real machines at Sail.

The limits are a few times what was measured when they were written. An agent's reply takes a view, a box and a commit
as a command does, so commands do for both.
"""

import asyncio
import json
import resource
import shutil
import time
from pathlib import Path
from statistics import median

import pytest

from minicomb import Step, step
from minicomb.engine.record.inputs import Entry
from minicomb.engine.run.runner import run_pipeline
from minicomb.plugins.sandboxes.sail import SailProvider
from minicomb.settings import SandboxSettings, Settings
from tests.live.needs import CLOUDS, needs
from tests.support.world import last_run

pytestmark = [pytest.mark.live, pytest.mark.timeout(1800), needs(*CLOUDS["sail"])]

MACHINE = SandboxSettings(use="sail", image="python:3.12-slim", cpus=8, memory_mb=16384, lifetime_s=1800)


async def run(pipeline: Step, folder: Path) -> None:
    try:
        await run_pipeline(pipeline, [Entry()], folder, Settings(sandboxes={"default": MACHINE}))
        record = last_run(folder)
        [id] = record.ids()
        outcome = json.loads((record.folder(id) / "item.json").read_text())
        assert outcome["status"] == "done", outcome["reason"]
    finally:  # Otherwise Sail would keep these gigabytes for a month, and pytest for a while.
        for item in last_run(folder).state().items.values():
            if save := item.kept.save:
                await SailProvider().forget(save.id)
        shutil.rmtree(folder)


@pytest.mark.parametrize(
    "make, limit_s",
    [
        pytest.param("mkdir data", 3, id="empty"),
        pytest.param("mkdir data; for i in 1 2 3; do head -c 1G /dev/urandom > data/$i; done", 3, id="3 GB"),
        pytest.param(
            "for d in {1..1000}; do mkdir -p data/$d; for i in {1..100}; do echo $d $i > data/$d/$i; done; done",
            15,
            id="100,000 files",
        ),
    ],
)
async def test_a_reply_takes_little_time_and_space_in_a_large_folder(tmp_path, make, limit_s):
    took, used_mb = [], []

    @step
    async def pipeline(ws):
        await ws.run(make, writes="data/")
        for number in range(10):
            began = time.monotonic()
            reply = await ws.run(f"echo {number} > data/new; df --output=used -BM . | tr -dc 0-9", writes="data/")
            took.append(time.monotonic() - began)
            used_mb.append(int(reply.stdout))

    memory_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    await run(pipeline, tmp_path)
    grown_mb = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - memory_kb) / 1024
    print(f"\n{median(took):.2f} s for a reply, disk in MB {used_mb}, {grown_mb:.0f} MB of memory here")
    assert median(took) < limit_s
    assert used_mb[-1] - used_mb[1] < 100, "each version takes space for the whole folder"
    assert grown_mb < 500, "minicomb holds the files in its memory"


async def test_40_agents_can_work_at_once(tmp_path):
    took = []

    @step
    async def pipeline(ws):
        await ws.run("mkdir {1..40}; touch {1..40}/{1..50}", writes=None)
        began = time.monotonic()
        await asyncio.gather(*(ws.run(f"echo x > {n}/1; sleep 5", writes=f"{n}/") for n in range(1, 41)))
        took.append(time.monotonic() - began)

    await run(pipeline, tmp_path)
    print(f"\n{took[0]:.1f} s for all 40, which work for 5 s")
    assert took[0] < 60
