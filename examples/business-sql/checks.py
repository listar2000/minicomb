"""What code can decide about a draft. The first two checks hold rules of NVIDIA's prompts, the others are ours."""

import re
import sqlite3
from contextlib import closing

from grade import run, same

from minicomb import Workspace, check

HEADERS = (
    "-- Core Tables",
    "-- Distractor Tables",
    "-- Sample Data for Core Tables",
    "-- Sample Data for Distractor Tables",
)
YEAR = re.compile(r"\b(?:19|20)\d\d(?:-\d\d)*\b")  # Alone or with the rest of a date.
CLOCK = re.compile(r"\bCURRENT_(DATE|TIME|TIMESTAMP)\b|'now'|\b(date|time|datetime|julianday)\(\s*\)", re.IGNORECASE)

_TABLES = "SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"


def parts(script: str) -> list[str]:
    """What stands below each of the four headers."""
    return [part.strip() for part in re.split("|".join(f"^{header} *$" for header in HEADERS), script, flags=re.M)[1:]]


def second_script(ws: Workspace) -> str:
    """The second copy of the database: the tables of the first, with other rows."""
    core, distractors, *_ = parts(ws.read("database.sql"))
    return "\n\n".join([core, distractors, ws.json("second_copy.json")["inserts"]])


def by_name(script: str) -> str:
    """The same database with its tables in the order of their names, and without the headers."""
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(script)
        return "\n".join(db.iterdump()) + "\n"


def backwards(script: str) -> str:
    """The same database with the rows of each table stored from last to first, so that a query which leaves equals to
    luck returns something else."""
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(script)
        for (table,) in db.execute(_TABLES).fetchall():
            rows = db.execute(f'SELECT * FROM "{table}"').fetchall()
            # A copy has no primary key, which would put the rows in order again.
            db.execute(f'CREATE TABLE "copy of {table}" AS SELECT * FROM "{table}" WHERE 0')
            db.executemany(f'INSERT INTO "copy of {table}" VALUES ({", ".join("?" * len(rows[0]))})', reversed(rows))
            db.execute(f'DROP TABLE "{table}"')
            db.execute(f'ALTER TABLE "copy of {table}" RENAME TO "{table}"')
        return "\n".join(db.iterdump())


def in_order(ws: Workspace) -> bool:
    return bool(ws.json("deliverable.json")["order"].strip())


@check
def database_keeps_the_rules(ws: Workspace):
    script = ws.read("database.sql")
    if re.findall(r"^--.*?(?= *$)", script, flags=re.M) != list(HEADERS):
        yield f"database.sql needs these four comments, in this order and no others: {', '.join(HEADERS)}"
        return
    core, distractors, *rows = parts(script)
    yield from _faults("database.sql", core, distractors, "\n".join(rows))
    try:
        cores = len(_tables(core))
        others = len(_tables(core + distractors)) - cores
    except sqlite3.Error:
        return  # Already said.
    if not (3 <= cores <= 5 and 1 <= others <= 2):
        yield f"database.sql has {cores} core and {others} distractor tables, and needs 3-5 and 1-2"


def _faults(name: str, core: str, distractors: str, rows: str, most: int = 10):
    """What is wrong with one copy of the database, whose rows are in the file `name`."""
    texts_left_out = re.sub(r"'(?:[^']|'')*'", "''", core + distractors + rows)
    if "--" in texts_left_out or "/*" in texts_left_out:
        yield f"{name} has a comment beside the statements, which may tell the analyst something"
    if CLOCK.search(rows):
        yield f"{name}: the rows depend on the clock; write dates as they are"
    with closing(sqlite3.connect(":memory:")) as db:
        try:
            db.executescript(core + distractors + rows)
            db.execute("PRAGMA foreign_key_check").fetchall()  # It fails for a foreign key that can lead nowhere.
        except sqlite3.Error as error:
            yield f"{name} does not run in SQLite: {error}"
            return
        for table in _tables(core + distractors):
            count = db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
            if not 5 <= count <= most:
                yield f"{name}: {table} has {count} rows, and needs 5-{most}"


def _broken_links(script: str) -> set[tuple[str, str]]:
    """Which tables refer to rows that another table does not have. The request may be about just that."""
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(script)
        return {(table, parent) for table, _, parent, _ in db.execute("PRAGMA foreign_key_check")}


def _tables(ddl: str) -> list[str]:
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(ddl)
        return [name for (name,) in db.execute(_TABLES)]


@check
def query_runs(ws: Workspace):
    query, database = ws.read("query.sql"), ws.read("database.sql")
    try:
        _, rows = run(database, query)
        _, again = run(backwards(database), query)
    except sqlite3.Error as error:
        yield f"query.sql does not run in SQLite: {error}"
        return
    if not any(value is not None for row in rows for value in row):
        yield "query.sql returns no values"
    if not same(rows, again, in_order=False):
        yield "query.sql returns other rows when the tables are stored in another order, so equals are left to luck"
    if CLOCK.search(query):
        yield "query.sql depends on the clock"
    core, distractors, *_ = parts(database)
    for table in set(_tables(core + distractors)) - set(_tables(core)):
        if re.search(rf"\b{table}\b", query, flags=re.IGNORECASE):
            yield f"query.sql reads {table}, which is a distractor table"


@check
def deliverable_fits(ws: Workspace):
    query, database, told = ws.read("query.sql"), ws.read("database.sql"), ws.json("deliverable.json")
    names, rows = run(database, query)
    if [column["name"] for column in told["columns"]] != names:
        yield f"`columns` has to name the columns of the query in its order, which are {', '.join(names)}"
    if in_order(ws) and not same(rows, run(backwards(database), query)[1], in_order=True):
        yield "`order` is not empty, but the query leaves equals in any order; leave it empty"
    texts = " ".join([told["order"], *told["settled"], *(column["holds"] for column in told["columns"])])
    # A name such as `orders` is also a word, but one with an underscore can only come from the database.
    for name in sorted(set(re.findall(r"\b\w+_\w+\b", texts)) - set(names)):
        if re.search(rf"\b{re.escape(name)}\b", database, flags=re.IGNORECASE):
            yield f"the texts name {name}, which the analyst has to find in the database"
    for date in sorted(set(YEAR.findall(texts)) - set(YEAR.findall(ws.read("request.txt") + query))):
        yield f"the texts name {date}, which is in neither the request nor the query; give the rule it follows from"


@check
def second_copy_tells_right_from_wrong(ws: Workspace):
    query, first, ordered = ws.read("query.sql"), ws.read("database.sql"), in_order(ws)
    core, distractors, *_ = parts(first)
    second, draft = second_script(ws), ws.json("second_copy.json")
    if problems := list(_faults("`inserts`", core, distractors, draft["inserts"], most=40)):
        yield from problems
        return
    try:
        _, rows = run(second, query)
    except sqlite3.Error as error:
        yield f"the right query does not run on the second copy: {error}"
        return
    for table, parent in _broken_links(second) - _broken_links(first):
        yield f"`inserts`: {table} refers to rows that {parent} does not have, which it never does in the first copy"
    if not rows or same(run(first, query)[1], rows, in_order=False):
        yield "the right query has to return rows on the second copy, and other rows than on the first"
    if not same(rows, run(backwards(second), query)[1], ordered):
        yield "on the second copy, the right query leaves equals to luck; change the rows so that nothing ties"
    if not 3 <= len(draft["wrong_queries"]) <= 6:
        yield f"`wrong_queries` has {len(draft['wrong_queries'])} queries, and needs 3-6"
    for wrong in draft["wrong_queries"]:
        try:
            _, wrong_rows = run(second, wrong["query"])
        except sqlite3.Error as error:
            yield f"the wrong query for {wrong['mistake']!r} does not run: {error}"
            continue
        if same(rows, wrong_rows, ordered):
            yield f"the wrong query for {wrong['mistake']!r} returns the right rows; `inserts` has to show it"
