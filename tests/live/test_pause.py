"""Pausing a run from another terminal and going on, on each sandbox. It needs no model."""

import asyncio
import subprocess
import sys
import time
from pathlib import Path

import pytest

from minicomb.engine.record.names import when_started
from tests.live.needs import leave_nothing
from tests.support.world import last_run, write_files

pytestmark = [pytest.mark.live, pytest.mark.timeout(600)]

HARNESS = r'''
from minicomb.protocols import ReplyEvent

class Notes:
    """Writes the number of each reply. The first one then works for two minutes, or until it is stopped."""

    install = "true"
    session = None
    run = """
echo reply >> "$MEMORY/replies"
echo "note $(wc -l < "$MEMORY/replies")" >> notes.md
echo written
[ "$(cat notes.md)" != "note 1" ] || sleep 120
"""

    async def read(self, output):
        async for line in output:
            yield ReplyEvent("text", line)
        yield ReplyEvent("done")
'''
PIPELINE = """
from minicomb import Agent, step

@step(input="trip.json", writes="notes.md")
async def notes(ws):
    await Agent("writer").work(ws, "Write notes.md.")
"""


def test_a_run_that_is_paused_in_a_reply_goes_on_with_its_files_and_session(use, provider, tmp_path):
    settings = f"""
[provider.none]
url = "http://127.0.0.1:1/v1"

[agent.writer]
model = "none:none"
harness = "my_harness:Notes"

[sandbox.default]
use = "{use}"
image = "python:3.12-slim"
lifetime_s = 600
"""
    write_files(tmp_path, {"my_harness.py": HARNESS, "trips.py": PIPELINE, "minicomb.toml": settings})
    write_files(tmp_path, {"trip.json": {"stops": ["the river"]}})
    minicomb, records = Path(sys.executable).with_name("minicomb"), tmp_path / "records"
    commands: list[subprocess.Popen[bytes]] = []

    def start(*arguments: str) -> subprocess.Popen[bytes]:
        commands.append(subprocess.Popen([minicomb, *arguments], cwd=tmp_path))
        return commands[-1]

    try:
        run = start("run", "trips.py:notes", "trip.json")
        while not when_started(records) or all(event.kind != "text" for event in last_run(records).events()):
            assert run.poll() is None, "it ended before the agent wrote anything"
            time.sleep(0.5)
        assert start("pause").wait() == 0
        run.wait()
        record = last_run(records)
        [paused] = record.state().items.values()
        assert paused.status == "paused"
        assert not paused.unsaved and not paused.kept.machines

        assert start("resume").wait() == 0
        assert (record.folder(paused.id) / "output/notes.md").read_text() == "note 1\nnote 2\n"
    finally:
        for command in commands:
            command.terminate()  # It then stops its sandbox itself. Nothing happens to one that has ended.
            command.wait(120)
        asyncio.run(leave_nothing(provider, records))
