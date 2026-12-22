"""One tiny pipeline through the command line, on Modal and OpenRouter."""

import os
from pathlib import Path

import pytest

from minicomb.cli import main
from minicomb.record import open_record
from tests.live.needs import MODAL_KEYS, MODEL, OPENROUTER_KEY, OPENROUTER_URL, needs
from tests.support.world import write_files

pytestmark = [pytest.mark.live, pytest.mark.timeout(900), needs(OPENROUTER_KEY, MODEL, *MODAL_KEYS)]

PIPELINE = '''
from minicomb import LLM, Agent, Rubric, check, step

@check
def ends_as_agreed(ws):
    """Its rule is not in the prompt, so the agent learns it from the problem."""
    lines = ws.read("brief.md").strip().splitlines()
    if lines[-1] != "END":
        yield f"The last line of brief.md is {lines[-1]!r}. It has to be END."

on_topic = Rubric(LLM("editor"), {"topic": "brief.md is about the topic in input.json."})

@step(needs="input.json", makes="brief.md")
async def brief(ws):
    work = await Agent("writer").work(
        ws, "Write brief.md: two plain sentences about the topic in input.json.", until=[ends_as_agreed, on_topic]
    )
    return {"attempts": work.attempts}
'''


def test_a_pipeline_runs_and_resumes_from_the_command_line(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    write_files(
        tmp_path,
        {
            "brief.py": PIPELINE,
            "items/rain/input.json": {"topic": "why it rains"},
            "minicomb.toml": f"""
[endpoint.default]
url = "{OPENROUTER_URL}"
key_env = "{OPENROUTER_KEY}"

[sandbox.default]
use = "modal"
image = "python:3.12-slim"

[agent.writer]
model = "{os.environ[MODEL]}"

[llm.editor]
model = "{os.environ[MODEL]}"
""",
        },
    )
    command = ["run", "brief.py:brief", "items", "--out", "june"]

    assert main(command) == 0, capsys.readouterr().out
    record = open_record(Path("june"))
    item = record.item("rain")
    assert "rain" in item.workspace.read("brief.md").lower()
    assert item.value["attempts"] >= 2
    spent = record.state().cost_usd
    assert spent > 0

    assert main(command) == 0
    assert open_record(Path("june")).state().cost_usd == spent, "nothing is done again"

    main(["show", "june", "rain"])
    assert "attempts" in capsys.readouterr().out

    key = os.environ[OPENROUTER_KEY].encode()
    leaks = [path.name for path in Path("june").rglob("*") if path.is_file() and key in path.read_bytes()]
    assert leaks == []
