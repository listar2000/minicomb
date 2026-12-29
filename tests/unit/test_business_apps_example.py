"""The example `business-apps` still runs on this version of minicomb, with scripted agents and trials."""

import json
from pathlib import Path

import pytest

EXAMPLE = Path(__file__).parents[2] / "examples/business-apps"

SCHEMA = """
CREATE TABLE claims (id INTEGER PRIMARY KEY, status TEXT NOT NULL);
CREATE TABLE notes (id INTEGER PRIMARY KEY);
"""
DATA = """
INSERT INTO claims (id, status) VALUES (1, 'open');
INSERT INTO claims (id, status) VALUES (2, 'a; b');
INSERT INTO notes (id) VALUES (1);
"""
IN_BULK = "INSERT INTO claims (id, status) VALUES (1, 'open'), (2, 'open');"
SERVER = """
import sqlite3
from pathlib import Path

from mcp.server import MCPServer

mcp = MCPServer("Claims")


@mcp.tool()
def close_claim(claim_id: int) -> dict:
    with sqlite3.connect(Path(__file__).with_name("db.sqlite")) as database:
        database.execute("UPDATE claims SET status = 'closed' WHERE id = ?", (claim_id,))
    return {"closed": claim_id}


mcp.run()
"""
VERIFIER = """
import sqlite3


def verify_task_completion(initial_db_path, final_db_path, final_answer):
    [status] = sqlite3.connect(final_db_path).execute("SELECT status FROM claims WHERE id = 1").fetchone()
    return {"result": "complete" if status == "closed" else "others"}
"""


def interface(name: str, table: str) -> str:
    argument = {"type": "integer", "required": True, "description": "The claim.", "example": 7}
    function = {"name": name, "description": "Close a claim.", "arguments": {"claim_id": argument}}
    return json.dumps({"functions": [function | {"returns": {"closed": "integer"}, "tables": [table]}]})


def requests(count: int) -> str:
    asked = [{"name": f"close-{n}", "text": f"Close claim {n}.", "report": {"id": "Its ID."}} for n in range(count)]
    return json.dumps({"app": "ClaimWise", "requests": asked})


async def test_business_apps_keeps_the_tasks_that_are_proven(world, load_example):
    pytest.importorskip("mcp.server.mcpserver")  # From the `harbor` extra. The app's own image has another version.
    pipeline = load_example("business-apps")
    drafts = {
        "# Write 2 requests": ("requests.json", [requests(1), requests(2)]),
        "# Design the app's database": ("app/schema.sql", ["CREATE TABLE;", SCHEMA]),
        "# Fill the app's database": ("app/data.sql", [IN_BULK, DATA.replace("(2,", "(1,"), DATA]),
        "# Design the app's functions": (
            "interface.json",
            [interface("x", "bills"), interface("close_claim", "claims")],
        ),
        "# Write the app": ("app/server.py", ["import nothing", SERVER.replace("claim_id", "id"), SERVER]),
        "# Write the verifier": ("tests/verify.py", ["def verify_task_completion(a, b, c): return {}", VERIFIER]),
    }

    def author(turn):
        opening = next(t.message for t in world.turns("author") if t.chat == turn.chat).splitlines()[0]
        if opening.startswith("# Do one request"):
            assert not turn.exists("tests/verify.py"), "the solution is written without a look at the verifier"
            turn.write("solution/solve.sh", "echo right" if "0" in turn.read("request.md") else "echo wrong")
            turn.write("near-miss.sh", "echo hurry; exit 7" if turn.number == 1 else "echo hurry")
        elif opening.startswith("# Find out who is wrong"):
            return "It cannot be done with this app."
        else:
            file, versions = next(draft for start, draft in drafts.items() if opening.startswith(start))
            turn.write(file, versions[turn.number - 1])

    world.agent("author", author)
    world.agent("solver")
    world.trials(
        lambda run: float((run.task / "solution/solve.sh").read_text() == "echo right") if not run.solver else 1.0
    )
    scenario = json.loads((EXAMPLE / "items/insurance-claims/scenario.json").read_text())
    world.arguments = {"requests": 2}
    item = await world.run_one(pipeline.build_app, {"scenario.json": scenario})

    assert item.status == "done", item.reason
    problems = "\n".join(turn.message for turn in world.turns("author") if turn.number > 1)
    for expected in (
        "is too short",
        "1 of 1 statements fail",
        "app/data.sql leaves these tables empty: notes",
        "app/data.sql: 1 statements write several records each",
        "UNIQUE constraint failed",
        "uses the table bills; there are only claims, notes",
        "No module named 'nothing'",
        "takes the arguments ['id'], but in interface.json it takes ['claim_id']",
        "tests/verify.py fails when nobody has done anything yet",
        "near-miss.sh breaks off with the exit code 7. The end of what it printed:\nhurry",
    ):
        assert expected in problems
    first, second = json.loads(item.files["report.json"])["tasks"]
    assert first == {"name": "01-close-0", "kept": True, "repaired": False, "solver_passed": 2, "solver_trials": 2}
    assert not second["kept"] and "The task's own solution got a reward of 0.0" in second["why"]
    task = "tasks/01-close-0"
    instruction = item.files[f"{task}/instruction.md"]
    assert instruction.startswith("Close claim 0.\n\nWrite the answer to `/work/answer.json`")
    assert "- `id`: Its ID.\n\nYou do this in ClaimWise," in instruction
    assert item.files[f"{task}/environment/app/server.py"] == SERVER
    assert not any(name.startswith("tasks/02") for name in item.files)
