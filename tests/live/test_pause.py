"""Pausing a run from another terminal and going on, on each sandbox. It needs no model."""

import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.support.world import last_run, write_files

pytestmark = [pytest.mark.live, pytest.mark.timeout(600)]

HARNESS = r'''
from minicomb.protocols import ReplyEvent

class Notes:
    """Writes a line in each reply. The first reply then works until it is stopped."""

    install = "true"
    session = None
    run = """
echo note >> notes.md
echo reply >> "$MEMORY/replies"
echo written
[ "$(wc -l < "$MEMORY/replies")" -gt 1 ] || sleep 600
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


def test_a_run_that_is_paused_in_a_reply_goes_on_with_its_files_and_session(use, tmp_path):
    settings = f"""
[provider.none]
url = "http://127.0.0.1:1/v1"

[agent.writer]
model = "none:none"
harness = "my_harness:Notes"

[sandbox.default]
use = "{use}"
image = "python:3.12-slim"
"""
    write_files(tmp_path, {"my_harness.py": HARNESS, "trips.py": PIPELINE, "minicomb.toml": settings})
    write_files(tmp_path, {"trip.json": {"stops": ["the river"]}})
    minicomb = Path(sys.executable).with_name("minicomb")

    def wrote() -> bool:
        return (tmp_path / "records").exists() and any(
            event.kind == "text" for event in last_run(tmp_path / "records").events()
        )

    run = subprocess.Popen([minicomb, "run", "trips.py:notes", "trip.json"], cwd=tmp_path)
    while not wrote():
        assert run.poll() is None, "it ended before the agent wrote anything"
        time.sleep(0.5)
    subprocess.run([minicomb, "pause"], cwd=tmp_path, check=True)
    run.wait()
    record = last_run(tmp_path / "records")
    [paused] = record.state().items.values()
    assert paused.status == "paused"
    assert not paused.unsaved and not paused.kept.machines

    subprocess.run([minicomb, "resume"], cwd=tmp_path, check=True)
    [id] = record.ids()
    assert (record.folder(id) / "output/notes.md").read_text() == "note\nnote\n"
