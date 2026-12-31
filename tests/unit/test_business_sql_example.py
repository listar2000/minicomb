"""What the checks and the grader of the example `business-sql` decide."""

import importlib
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support.world import write_files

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
ROWS = "\n".join(line for line in DATABASE.splitlines() if line.startswith("INSERT"))
OTHER_ROWS = ROWS.replace("'80'", "'$95'")


def told(columns=("branch", "taken"), settled="Only the best three count."):
    return {
        "columns": [{"name": name, "holds": "a value"} for name in columns],
        "order": "Most money first.",
        "settled": [settled],
    }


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


RIGHT = "SELECT b FROM t ORDER BY b"


@pytest.mark.parametrize(
    ("query", "passes"),
    [(RIGHT, True), ("VALUES (1), (2)", False), ("VALUES (3), (4)", False), (f"{RIGHT} DESC", False)],
    ids=["right", "only on the first copy", "only on the second copy", "in the wrong order"],
)
def test_a_query_has_to_be_right_on_both_copies(tmp_path, query, passes):
    grader = (EXAMPLE / "grade.py").read_text().replace("/app/", "./")
    copy = "CREATE TABLE t (b); INSERT INTO t VALUES ({}), ({});"
    files = {"first.sql": copy.format(1, 2), "second.sql": copy.format(3, 4), "reference.sql": RIGHT}
    write_files(tmp_path, {**files, "grade.py": grader, "query.sql": query})
    command = [sys.executable, "grade.py", "--in-order"]
    graded = subprocess.run(command, cwd=tmp_path, check=False, capture_output=True, text=True)
    assert (graded.returncode == 0) is passes, graded.stderr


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


DRAFT = {
    "request.txt": REQUEST,
    "database.sql": DATABASE,
    "query.sql": QUERY,
    "deliverable.json": told(),
    "second_copy.json": {"inserts": OTHER_ROWS, "wrong_queries": WRONG},
}
NO_ERROR = [{"mistake": "none", "query": QUERY}]


@pytest.mark.parametrize(
    ("file", "draft", "because"),
    [
        ("request.txt", REQUEST, ""),
        ("database.sql", DATABASE.replace("-- Distractor", "-- Unneeded"), "four comments"),
        ("database.sql", DATABASE.replace("name TEXT", "name TEXT -- dirty"), "comment beside"),
        ("database.sql", DATABASE.replace("branches (id));", "branches (name));"), "foreign key mismatch"),
        ("database.sql", DATABASE.replace(", (5, 5, '50')", ""), "sales has 4 rows"),
        ("database.sql", DATABASE.replace("'50'", "date('now')"), "depend on the clock"),
        ("database.sql", DATABASE + "ATTACH ':memory:' AS other;", "too many attached databases"),
        ("database.sql", re.sub("(?m)^.*clerks.*$", "", DATABASE).replace("clerk", "branche"), "needs 3-5"),
        ("query.sql", QUERY.replace("b.name", "b.town"), "does not run"),
        ("query.sql", QUERY.replace("LIMIT 3", "LIMIT 3 + 0 * unixepoch()"), "depends on the clock"),
        ("query.sql", QUERY.replace("sales s", "Sales_Archive s"), "a distractor table"),
        ("query.sql", QUERY.replace("LIMIT", "LIMIT 0 OFFSET"), "returns no values"),
        ("query.sql", "SELECT name FROM branches ORDER BY id > 0 LIMIT 3;", "left to luck"),
        ("deliverable.json", told(columns=["branch"]), "are branch, taken"),
        ("deliverable.json", told(settled="Leave out sales_archive."), "name sales_archive"),
        ("deliverable.json", told(settled="Count from 2024-07-01."), "name 2024-07-01"),
        ("to_find.txt", "Keep current sales.\n\n", ""),
        ("to_find.txt", "Keep current sales.\n\nOnly the best three count.\n", "copied from to_find.txt"),
        (
            "second_copy.json",
            {"inserts": OTHER_ROWS.replace("(5, 5, '50')", "(5, 6, '50')"), "wrong_queries": WRONG},
            "rows that clerks does not have",
        ),
        ("second_copy.json", {"inserts": ROWS, "wrong_queries": WRONG}, "other rows than on the first"),
        ("second_copy.json", {"inserts": OTHER_ROWS, "wrong_queries": NO_ERROR}, "has 1 queries"),
        ("second_copy.json", {"inserts": OTHER_ROWS, "wrong_queries": NO_ERROR}, "'none' returns the right rows"),
    ],
)
async def test_the_checks_refuse_a_bad_draft(problems, module, file, draft, because):
    checks = module("checks")
    in_order = [
        checks.database_keeps_the_rules,
        checks.query_runs,
        checks.deliverable_fits,
        checks.second_copy_tells_right_from_wrong,
    ]

    found = await problems(DRAFT | {file: draft}, *in_order)

    assert because in found and bool(because) == bool(found)
