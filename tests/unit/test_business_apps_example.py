"""The example `business-apps` still runs on this version of minicomb, with scripted agents and trials."""

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support.world import write_files

EXAMPLE = Path(__file__).parents[2] / "examples/business-apps"

SCHEMA = """
CREATE TABLE claims (id INTEGER PRIMARY KEY, status TEXT NOT NULL);
CREATE TABLE notes (id INTEGER PRIMARY KEY);
CREATE TRIGGER note_deleted AFTER DELETE ON claims BEGIN
    INSERT INTO notes (id) VALUES (OLD.id);
END;
"""
DATA = """
INSERT INTO claims (id, status) VALUES (1, 'open');
INSERT INTO claims (id, status) VALUES (2, 'a; b');
INSERT INTO notes (id) VALUES (1);
"""
IN_BULK = "INSERT INTO claims (id, status) VALUES (1, 'open'), (2, 'open');"
SOLUTION = 'echo right > "$HOME/found"'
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
    return {"result": {"closed": "complete", "open": "others"}[status]}
"""


def interface(name: str, table: str) -> str:
    argument = {"type": "integer", "required": True, "description": "The claim.", "example": 7}
    function = {"name": name, "description": "Close a claim.", "arguments": {"claim_id": argument}}
    return json.dumps({"functions": [function | {"returns": {"closed": "integer"}, "tables": [table]}]})


def requests(count: int) -> str:
    asked = [{"name": f"close-{n}", "text": f"Close claim {n}.", "report": {"id": "Its ID."}} for n in range(count)]
    return json.dumps({"app": "ClaimWise", "requests": asked})


async def test_business_apps_keeps_the_tasks_that_are_proven(world, load_example, tmp_path, monkeypatch):
    pytest.importorskip("mcp.server.mcpserver")  # From the `harbor` extra. The app's own image has another version.
    # The image has this command, which starts the app afresh. The scripts of this test do not use the app.
    write_files(tmp_path, {"bin/reload": "#!/bin/sh\n"})
    (tmp_path / "bin/reload").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}/bin:{os.environ['PATH']}")
    pipeline = load_example("business-apps")
    drafts = {
        "# Write 2 requests": ("requests.json", [requests(1), requests(2)]),
        "# Design the app's database": ("app/schema.sql", ["CREATE TABLE;", SCHEMA]),
        "# Fill the app's database": ("app/data.sql", [IN_BULK, DATA.replace("'open'", "'o'pen'"), DATA]),
        "# Design the app's functions": (
            "interface.json",
            [interface("x", "bills"), interface("close_claim", "claims")],
        ),
        "# Write the app": ("app/server.py", ["import nothing", SERVER.replace("claim_id", "id"), SERVER]),
        "# Write the verifier": ("tests/verify.py", ["def verify_task_completion(a, b, c): return {}", VERIFIER]),
    }

    def author(reply):
        opening = next(t.message for t in world.replies("author") if t.session == reply.session).splitlines()[0]
        if opening.startswith("# Do one request"):
            assert not reply.exists("tests"), "the solution is written without a look at the verifier"
            reply.write("solution/solve.sh", SOLUTION)
            reply.write("near-miss.sh", 'cat "$HOME/found"' if reply.number == 1 else "echo hurry")
        elif opening.startswith("# Find out who is wrong"):
            return "It cannot be done with this app."
        else:
            file, versions = next(draft for start, draft in drafts.items() if opening.startswith(start))
            reply.write(file, versions[reply.number - 1])

    def trial(run):
        if run.solver:
            return 1.0
        solves = (run.task / "solution/solve.sh").read_text() == SOLUTION
        # The tests of the second task have it the wrong way round.
        return float(solves == ("claim 0" in (run.task / "instruction.md").read_text()))

    world.agent("author", author)
    world.agent("solver")
    world.trials(trial)
    scenario = json.loads((EXAMPLE / "items/insurance-claims/scenario.json").read_text())
    world.arguments = {"requests": 2}
    item = await world.run_one(pipeline.build_app, {"scenario.json": scenario})

    assert item.status == "done", item.reason
    problems = "\n".join(reply.message for reply in world.replies("author") if reply.number > 1)
    for expected in (
        "is too short",
        "1 of 1 statements fail",
        "app/data.sql leaves these tables empty: notes",
        "app/data.sql: 1 statements write several records each",
        "app/data.sql: 1 of 3 INSERTs are lost",
        "uses the table bills; there are only claims, notes",
        "No module named 'nothing'",
        "takes the arguments ['id'], but in interface.json it takes ['claim_id']",
        "tests/verify.py fails when nobody has done anything yet",
        "near-miss.sh breaks off with the exit code 1",
    ):
        assert expected in problems
    first, second = json.loads(item.files["report.json"])["tasks"]
    assert first == {"name": "01-close-0", "kept": True, "repaired": False, "solver_passed": 2, "solver_trials": 2}
    assert not second["kept"] and "The task's own solution got a reward of 0.0" in second["why"]
    messages = [reply.message for reply in world.replies("author")]
    [repair] = [message for message in messages if message.startswith("# Find out who is wrong")]
    for refused in (
        "A solution that does nothing got the full reward",
        "The wrong solution near-miss.sh got the full reward",
    ):
        assert refused in repair
    task = "tasks/01-close-0"
    instruction = item.files[f"{task}/instruction.md"]
    assert instruction.startswith("Close claim 0.\n\nWrite the answer to `/work/answer.json`")
    assert "- `id`: Its ID.\n\nYou do this in ClaimWise," in instruction
    assert item.files[f"{task}/environment/app/server.py"] == SERVER
    assert not any(name.startswith("tasks/02") for name in item.files)

    # Right work, no work, and work on which the verifier breaks off.
    write_files(tmp_path, item.files)
    assert [reward(tmp_path / task, status) for status in ("closed", "open", "odd")] == ["1\n", "0\n", None]


def reward(task: Path, status: str) -> str | None:
    """Run the task's own tests on an app whose first claim was left in this status."""
    app, given = task / "environment/app", task / "reward.txt"
    subprocess.run([sys.executable, app / "build.py"], check=True, capture_output=True)
    with sqlite3.connect(app / "db.sqlite") as database:
        database.execute("UPDATE claims SET status = ? WHERE id = 1", (status,))
    script = (task / "tests/test.sh").read_text()
    for folder, here in {"/tests": task / "tests", "/srv/app": app, "/work": task, "/logs/verifier": task}.items():
        script = script.replace(f"{folder}/", f"{here}/")
    given.unlink(missing_ok=True)
    subprocess.run(["bash", "-c", script], check=False, capture_output=True)
    return given.read_text() if given.exists() else None
