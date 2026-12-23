"""One tiny pipeline through the command line, on Modal."""

import sys
from pathlib import Path

import pytest

from minicomb.cli import main
from minicomb.engine.record import open_record
from tests.live.needs import MODAL_KEYS, SERVICES, Service, needs
from tests.support.world import write_files

pytestmark = [pytest.mark.live, pytest.mark.timeout(900), needs(*MODAL_KEYS)]

PIPELINE = '''
from minicomb import LLM, Agent, Rubric, check, step

@check
def ends_as_agreed(ws):
    """Its rule is not in the prompt, so the agent learns it from the problem."""
    lines = ws.read("plan.md").strip().splitlines()
    if lines[-1] != "END":
        yield f"The last line of plan.md is {lines[-1]!r}. It has to be END."

complete = Rubric(LLM("editor"), {"complete": "plan.md mentions every stop in trip.json."})

@step(needs="trip.json", makes="plan.md")
async def day_plan(ws):
    work = await Agent("writer").work(
        ws, "Write plan.md: two plain sentences on a day at the stops in trip.json.", until=[ends_as_agreed, complete]
    )
    return {"attempts": work.attempts}
'''


@pytest.mark.parametrize("service", SERVICES)
def test_a_pipeline_runs_and_resumes_from_the_command_line(service: Service, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delitem(sys.modules, "trips", raising=False)  # Each service gets its own file of that name.
    write_files(
        tmp_path,
        {
            "trips.py": PIPELINE,
            "items/bonn/trip.json": {"stops": ["the river", "the market"]},
            "minicomb.toml": f"""
[endpoint.default]
url = "{service.url}"
key_env = "{service.key_env}"

[sandbox.default]
use = "modal"
image = "python:3.12-slim"

[agent.writer]
provider = "{service.providers["pi"]}"
model = "{service.model}"

[llm.editor]
model = "{service.model}"
""",
        },
    )
    command = ["run", "trips.py:day_plan", "items", "--out", "june"]

    assert main(command) == 0, capsys.readouterr().out
    record = open_record(Path("june"))
    item = record.item("bonn")
    assert "river" in item.workspace.read("plan.md").lower()
    assert item.value["attempts"] >= 2
    spent = record.state()
    assert spent.tokens > 0
    assert spent.cost_usd > 0, "Pi knows the prices"
    assert spent.some_cost_unknown != service.says_cost, "the editor is no agent, so only the service can tell"

    assert main(command) == 0
    assert open_record(Path("june")).state().tokens == spent.tokens, "nothing is done again"

    main(["show", "june", "bonn"])
    assert "attempts" in capsys.readouterr().out

    key = service.key.encode()
    leaks = [path.name for path in Path("june").rglob("*") if path.is_file() and key in path.read_bytes()]
    assert leaks == []
