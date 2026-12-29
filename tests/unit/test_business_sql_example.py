"""The example `business-sql`, with scripted models in place of real ones."""

import importlib
import json
import re
import sqlite3
from pathlib import Path

import pytest

from minicomb.protocols import CompletionRequest
from tests.support.fakes import TrialRun
from tests.support.world import score

EXAMPLE = Path(__file__).parents[2] / "examples/business-sql"
REQUEST = "Which branches took in the most money, best first?"
DATABASE = """\
-- Core Tables
CREATE TABLE branches (id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE clerks (id INTEGER PRIMARY KEY, branch_id INTEGER REFERENCES branches (id));
CREATE TABLE sales (id INTEGER PRIMARY KEY, clerk_id INTEGER REFERENCES clerks (id), amount TEXT);
-- Distractor Tables
CREATE TABLE sales_archive (id INTEGER PRIMARY KEY, clerk_id INTEGER REFERENCES clerks (id), amount TEXT);
-- Sample Data for Core Tables
INSERT INTO branches VALUES (1, 'North'), (2, 'South'), (3, 'East'), (4, 'West'), (5, 'Port');
INSERT INTO clerks VALUES (1, 1), (2, 2), (3, 3), (4, 4), (5, 5);
INSERT INTO sales VALUES (1, 1, '$90'), (2, 2, '80'), (3, 3, '$70'), (4, 4, '60'), (5, 5, '50');
-- Sample Data for Distractor Tables
INSERT INTO sales_archive VALUES (1, 1, '1'), (2, 1, '2'), (3, 1, '3'), (4, 1, '4'), (5, 1, '5');
"""
QUERY = """\
SELECT b.name AS branch, SUM(CAST(REPLACE(s.amount, '$', '') AS REAL)) AS taken
FROM sales s JOIN clerks c ON c.id = s.clerk_id JOIN branches b ON b.id = c.branch_id
GROUP BY b.id ORDER BY taken DESC LIMIT 3;
"""
HASTY = QUERY.replace("REPLACE(s.amount, '$', '')", "s.amount")
WRONG = [
    {"mistake": "reads $90 as 0", "query": HASTY},
    {"mistake": "worst first", "query": QUERY.replace("DESC", "ASC")},
    {"mistake": "lists all", "query": QUERY.replace("LIMIT 3", "")},
]
COLUMNS = [{"name": "branch", "holds": "its name"}, {"name": "taken", "holds": "dollars"}]


def inserts(database: str) -> str:
    return "\n".join(line for line in database.splitlines() if line.startswith("INSERT"))


@pytest.fixture
def example(world, load_example):
    """The example's pipeline, for a world in which every draft is good. A test replaces what a model says."""

    said = {
        "natural-language request": [REQUEST],
        "database architect": [DATABASE],
        "expert SQL programmer": [f"```sql\n{QUERY}```"],
        "A manager sent": [
            {"columns": COLUMNS, "order": "Most money first.", "settled": ["Only the best three count."]}
        ],
        "second copy": [
            {"inserts": inserts(DATABASE).replace("'80'", "'$95'"), "wrong_queries": WRONG},
        ],
        "points": 3,
    }

    def author(request: CompletionRequest):
        drafts = next(drafts for start, drafts in said.items() if start in request.messages[0].text[:500])
        return drafts.pop(0) if len(drafts) > 1 else drafts[0]

    def judge(request: CompletionRequest):
        return {name: score(said["points"], ("request.txt", REQUEST)) for name in request.schema["properties"]}

    def trial(run: TrialRun) -> int:
        """Grade as the task's own tests do. A solver gives the hasty answer."""
        grade, tests = importlib.import_module("grade"), run.task / "tests"
        answer = HASTY if run.solver else (run.task / "solution/solve.sh").read_text().partition("QUERY'\n")[2][:-13]
        copies = [(tests / name).read_text() for name in ("first.sql", "second.sql")]
        try:
            return int(all(grade.same(grade.run(copy, QUERY)[1], grade.run(copy, answer)[1], True) for copy in copies))
        except sqlite3.Error:
            return 0

    world.llm("author", author)
    world.llm("judge", judge)
    world.agent("solver")
    world.trials(trial)
    return load_example("business-sql").make_task, said


BLUEPRINT = json.loads((EXAMPLE / "items/1-risk-assessment/blueprint.json").read_text())


async def test_business_sql_makes_a_task_and_has_its_own_drafts_corrected(world, example):
    make_task, said = example
    [told], [second] = said["A manager sent"], said["second copy"]
    said["A manager sent"] = [
        told | {"columns": [{"name": "branch", "holds": "its name"}]},
        told | {"settled": ["Leave out sales_archive, and count from 2024-07-01."]},
        told,
    ]
    said["second copy"] = [
        second | {"inserts": inserts(DATABASE).replace("(5, 5, '50')", "(5, 6, '50')")},
        second | {"wrong_queries": [{"mistake": "none", "query": QUERY}]},
        second,
    ]
    item = await world.run_one(make_task, {"blueprint.json": BLUEPRINT})

    assert item.status == "done", (item.reason, item.problems)
    assert item.value == {"request": REQUEST, "solver": "0 of 4"}
    instruction = item.files["task/instruction.md"]
    assert REQUEST in instruction and "2. `taken`: dollars" in instruction and "- Only the best three" in instruction
    tables = re.findall(r"(?m)^(?:-- .*|CREATE TABLE \w+)", item.files["task/environment/database.sql"])
    assert [table.split()[-1] for table in tables] == ["branches", "clerks", "sales", "sales_archive"]
    assert "grade.py --in-order" in item.files["task/tests/test.sh"]
    heard = "\n".join(request.messages[0].text for request in world.requests("author"))
    for problem in ("are branch, taken", "name sales_archive", "name 2024-07-01", "rows that clerks does not have"):
        assert problem in heard
    assert "has 1 queries" in heard and "'none' returns the right rows" in heard
    assert importlib.import_module("grade").same([("Zoe\u0308", 1.0)], [("Zo\u00eb", "1")], in_order=True)


@pytest.mark.parametrize(
    ("draft", "becomes", "because"),
    [
        ("database architect", DATABASE.replace("-- Distractor", "-- Unneeded"), "four comments"),
        ("database architect", DATABASE.replace("name TEXT", "name TEXT -- dirty"), "comment beside"),
        ("database architect", DATABASE.replace("branches (id));", "branches (name));"), "foreign key mismatch"),
        ("database architect", DATABASE.replace(", (5, 5, '50')", ""), "sales has 4 rows"),
        ("database architect", DATABASE.replace("'50'", "date('now')"), "depend on the clock"),
        ("database architect", re.sub("(?m)^.*clerks.*$", "", DATABASE).replace("clerk", "branche"), "needs 3-5"),
        ("expert SQL programmer", QUERY.replace("b.name", "b.town"), "does not run"),
        ("expert SQL programmer", QUERY.replace("sales s", "Sales_Archive s"), "a distractor table"),
        ("expert SQL programmer", QUERY.replace("LIMIT", "LIMIT 0 OFFSET"), "returns no values"),
        ("expert SQL programmer", "SELECT name FROM branches ORDER BY id > 0 LIMIT 3;", "left to luck"),
        ("points", 2, "2 of 4 points"),
    ],
)
async def test_business_sql_drops_an_item_as_the_recipe_does(world, example, draft, becomes, because):
    make_task, said = example
    said[draft] = becomes if draft == "points" else [becomes]
    item = await world.run_one(make_task, {"blueprint.json": BLUEPRINT})
    assert item.status == "rejected", item.reason
    assert because in "\n".join(item.problems)
