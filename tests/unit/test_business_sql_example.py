"""The example `business-sql`, with scripted models in place of real ones."""

import importlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from minicomb.protocols import CompletionRequest
from tests.support.fakes import TrialRun
from tests.support.world import score

EXAMPLE = Path(__file__).parents[2] / "examples/business-sql"
REQUEST = "Which branches took in the most money, best first?"
DATABASE = """\
-- Core Tables
CREATE TABLE branches (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT);
CREATE TABLE clerks (id INTEGER PRIMARY KEY, branch_id INTEGER REFERENCES branches (id));
CREATE TABLE sales (id INTEGER PRIMARY KEY, clerk_id INTEGER REFERENCES clerks (id), amount TEXT);
-- Distractor Tables
CREATE TABLE sales_archive (id INTEGER PRIMARY KEY, clerk_id INTEGER REFERENCES clerks (id), amount TEXT);
-- Sample Data for Core Tables
INSERT INTO branches VALUES (1, 'North'), (2, 'South' || char(13) || char(10) || 'Side'), (3, 'East');
INSERT INTO branches VALUES (4, 'West'), (5, 'Port');
INSERT INTO clerks VALUES (1, 1), (2, 2), (3, 3), (4, 4), (5, 5);
INSERT INTO sales VALUES (1, 1, '$90'), (2, 2, '80'), (3, 3, '$70'), (4, 4, '60'), (5, 5, '50');
-- Sample Data for Distractor Tables
INSERT INTO sales_archive VALUES (1, 1, '1'), (2, 1, '2'), (3, 1, '3'), (4, 1, '4'), (5, 1, '5');
"""
QUERY = """\
SELECT REPLACE(b.name, char(13) || char(10), ' ') AS branch, SUM(CAST(REPLACE(s.amount, '$', '') AS REAL)) AS taken
FROM sales s JOIN clerks c ON c.id = s.clerk_id JOIN branches b ON b.id = c.branch_id
GROUP BY b.id ORDER BY taken DESC LIMIT 3;
"""
HASTY = QUERY.replace("REPLACE(s.amount, '$', '')", "s.amount")
WRONG = [
    {"mistake": "reads $90 as 0", "query": HASTY},
    {"mistake": "worst first", "query": QUERY.replace("DESC", "ASC")},
    {"mistake": "lists all", "query": QUERY.replace("LIMIT 3", "")},
]
TRIES = [
    # Right, in another shape. Then right on the first copy only, on the second only, and in the wrong order.
    """\
WITH paid AS (SELECT clerk_id, 1.0 * LTRIM(amount, '$') AS dollars FROM sales),
tidy AS (SELECT id, REPLACE(REPLACE(name, char(13), ''), char(10), ' ') AS name FROM branches)
SELECT tidy.name, SUM(dollars) FROM tidy, clerks, paid
WHERE branch_id = tidy.id AND clerk_id = clerks.id GROUP BY tidy.id ORDER BY 2 DESC LIMIT 3""",
    "VALUES ('North', 90), ('South Side', 80), ('East', 70)",
    "VALUES ('South Side', 95), ('North', 90), ('East', 70)",
    f"SELECT * FROM ({QUERY.strip().rstrip(';')}) ORDER BY taken",
]
COLUMNS = [{"name": "branch", "holds": "its name"}, {"name": "taken", "holds": "dollars"}]


def inserts(database: str) -> str:
    return "\n".join(line for line in database.splitlines() if line.startswith("INSERT"))


@pytest.fixture
def example(world, load_example, tmp_path):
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

    tries = iter(TRIES)

    def trial(run: TrialRun) -> int:
        """Run the task's own scripts, with a folder in place of the container's root."""
        root = tmp_path / f"container-{run.number}"
        for folder in ("app", "logs/verifier", "solution", "tests"):
            (root / folder).mkdir(parents=True)
        for file in [*run.task.glob("solution/*"), *run.task.glob("tests/*")]:
            text = re.sub(r"/(app|logs|tests)/", rf"{root}/\1/", file.read_bytes().decode())
            (root / file.relative_to(run.task)).write_text(text.replace("python3", sys.executable), newline="")
        if run.solver:
            (root / "app/query.sql").write_text(next(tries))
        else:
            subprocess.run(["sh", root / "solution/solve.sh"], check=True)
        subprocess.run(["sh", root / "tests/test.sh"], check=True, capture_output=True)
        return int((root / "logs/verifier/reward.txt").read_text())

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
        {"inserts": inserts(DATABASE), "wrong_queries": [{"mistake": "none", "query": QUERY}]},
        second,
    ]
    item = await world.run_one(make_task, {"blueprint.json": BLUEPRINT})

    assert item.status == "done", (item.reason, item.problems)
    assert item.value == {"request": REQUEST, "solver": "1 of 4"}
    assert [run.solver for run in world.trial_runs].count(None) == 3  # The right, the wrong and the missing query.
    assert not world.sandboxes, "only the trials need one"
    instruction = item.files["task/instruction.md"]
    assert REQUEST in instruction and "2. `taken`: dollars" in instruction and "- Only the best three" in instruction
    tables = re.findall(r"(?m)^(?:-- .*|CREATE TABLE \w+)", item.files["task/environment/database.sql"])
    assert [table.split()[-1] for table in tables] == ["branches", "clerks", "sales", "sales_archive"]
    assert "grade.py --in-order" in item.files["task/tests/test.sh"]
    heard = "\n".join(request.messages[0].text for request in world.requests("author"))
    for problem in (
        "are branch, taken",
        "name sales_archive",
        "name 2024-07-01",
        "rows that clerks does not have",
        "other rows than",
    ):
        assert problem in heard
    assert "has 1 queries" in heard and "'none' returns the right rows" in heard


@pytest.mark.parametrize(
    ("draft", "becomes", "because"),
    [
        ("database architect", DATABASE.replace("-- Distractor", "-- Unneeded"), "four comments"),
        ("database architect", DATABASE.replace("name TEXT", "name TEXT -- dirty"), "comment beside"),
        ("database architect", DATABASE.replace("branches (id));", "branches (name));"), "foreign key mismatch"),
        ("database architect", DATABASE.replace(", (5, 5, '50')", ""), "sales has 4 rows"),
        ("database architect", DATABASE.replace("'50'", "date('now')"), "depend on the clock"),
        ("database architect", DATABASE.replace("name TEXT", "name TEXT DEFAULT CURRENT_DATE"), "depend on the clock"),
        ("database architect", DATABASE + "ATTACH ':memory:' AS other;", "too many attached databases"),
        ("database architect", "", "four comments"),
        ("database architect", re.sub("(?m)^.*clerks.*$", "", DATABASE).replace("clerk", "branche"), "needs 3-5"),
        ("expert SQL programmer", QUERY.replace("b.name", "b.town"), "does not run"),
        ("expert SQL programmer", QUERY.replace("LIMIT 3", "LIMIT 3 + 0 * unixepoch()"), "depends on the clock"),
        ("expert SQL programmer", QUERY.replace("sales s", "Sales_Archive s"), "a distractor table"),
        ("expert SQL programmer", QUERY.replace("taken", "sales_archive"), "which are branch, sales_archive"),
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


@pytest.fixture
def module(load_example):
    load_example("business-sql")
    return importlib.import_module


THREE = [("open", 0.51), ("open", 0.50), ("open", 0.52)]


@pytest.mark.parametrize(
    ("right", "rows", "in_order", "verdict"),
    [
        (THREE, [THREE[2], THREE[0], THREE[1]], False, True),
        (THREE, [THREE[2], THREE[0], THREE[1]], True, False),
        ([(0.51,), (0.50,)], [(0.51,), (0.52,)], False, True),  # 0.50 fits only 0.51, which 0.51 has to give up.
        ([(0.50,)], [(0.52,)], False, False),
        ([(1,), (1,), (2,)], [(1,), (2,), (2,)], False, False),
        ([(1,), (1,)], [(1,)], False, False),
        ([(1, 2)], [(1,)], False, False),
        ([(None,)], [(0,)], False, False),
        ([("Zoe\u0308",)], [("Zo\u00eb",)], True, True),
        ([(90.0,)], [("90.00",)], True, True),
        ([("02139",)], [("2139",)], True, False),
        ([("02139",)], [(2139,)], True, False),
    ],
)
def test_the_grader_compares_rows(module, right, rows, in_order, verdict):
    assert module("grade").same(right, rows, in_order) is verdict


def test_rows_stored_backwards_differ_in_nothing_else(module):
    script = """\
PRAGMA foreign_keys = ON;
CREATE TABLE cities (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE COLLATE NOCASE);
CREATE TABLE trips (day TEXT, city INTEGER REFERENCES cities (id), CONSTRAINT once PRIMARY KEY (day, city));
INSERT INTO cities (name) VALUES ('Ulm'), ('Bonn'), ('Kiel');
INSERT INTO trips VALUES ('Mon', 1), ('Tue', 3);"""
    backwards = module("checks").run_backwards
    assert backwards(script, "SELECT id, name FROM cities WHERE name <> 'BONN'") == [(3, "Kiel"), (1, "Ulm")]
    assert backwards(script, "SELECT day FROM trips") == [("Tue",), ("Mon",)]


def test_the_clock_is_found_however_it_is_read(module):
    clock = module("checks").CLOCK
    read = ["current_date", "DATE( )", "unixepoch()", "strftime('%Y')", "date('now', '-1 day')", 'julianday("now")']
    assert all(map(clock.search, read))
    assert not any(map(clock.search, ["date(day)", "strftime('%Y', day)", "datetime('2024-01-01')", "known"]))
