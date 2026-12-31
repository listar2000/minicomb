"""One tiny pipeline through the command line, on Modal."""

import sys

import pytest

from minicomb.cli import main
from tests.live.needs import MODAL_KEYS, OPENROUTER, SERVICES, Service, needs
from tests.support.world import last_run, write_files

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

@step(input="trip.json", writes="plan.md")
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
            "trips/bonn.json": {"stops": ["the river", "the market"]},
            "minicomb.toml": f"""
[sandbox.default]
use = "modal"
image = "python:3.12-slim"

[agent.writer]
model = "{service.provider.name}:{service.model}"

[llm.editor]
model = "{service.provider.name}:{service.model}"
""",
        },
    )
    command = ["run", "trips.py:day_plan", "trips/bonn.json"]

    assert main(command) == 0, capsys.readouterr().out
    record = last_run()
    [bonn] = record.ids()
    assert "river" in (record.folder(bonn) / "output/plan.md").read_text().lower()
    state = record.state()
    assert state.items[bonn].ended["value"]["attempts"] >= 2
    assert state.tokens > 0
    assert state.cost_usd > 0, "Pi knows the prices"
    # The editor is no agent, so only the service can tell what it cost. At OpenRouter, Pi's price is an estimate.
    assert state.spent.some_cost_estimated == (not service.says_cost or service is OPENROUTER)

    assert main(["resume"]) == 0
    assert last_run().state().tokens == state.tokens, "nothing is done again"

    main(["show", bonn])
    assert "attempts" in capsys.readouterr().out

    key = service.key.encode()
    leaks = [path.name for path in record.path.rglob("*") if path.is_file() and key in path.read_bytes()]
    assert leaks == []
