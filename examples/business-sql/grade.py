"""Run queries on a small SQLite database and compare what they return. Every task gets this file for its tests."""

import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from unicodedata import normalize

SECONDS = 30
TOLERANCE = 0.01


def run(database: str, query: str) -> tuple[list[str], list[tuple]]:
    """The columns and the rows that `query` returns on the database that the script `database` makes.

    Raise `sqlite3.Error` for anything but one query that runs."""
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(database)
        db.execute("PRAGMA query_only = ON")
        end = time.monotonic() + SECONDS
        db.set_progress_handler(lambda: time.monotonic() > end, 10_000)
        cursor = db.execute(query)
        if cursor.description is None:
            raise sqlite3.ProgrammingError("it is not a query that returns rows")
        return [column[0] for column in cursor.description], cursor.fetchall()


def same(right: list[tuple], rows: list[tuple], in_order: bool) -> bool:
    if len(right) != len(rows):
        return False
    if in_order:
        return all(map(_same_row, right, rows))
    left = list(rows)
    for row in right:
        found = next((n for n, other in enumerate(left) if _same_row(row, other)), None)
        if found is None:
            return False
        del left[found]
    return True


def _same_row(right: tuple, row: tuple) -> bool:
    return len(right) == len(row) and all(map(_same_value, right, row))


def _same_value(right, value) -> bool:
    # An accented letter can be stored as one character or as two, and nobody can see which.
    right, value = (normalize("NFC", each) if isinstance(each, str) else each for each in (right, value))
    if right == value:
        return True
    try:
        return abs(float(right) - float(value)) <= TOLERANCE + 1e-9
    except (TypeError, ValueError):
        return False


if __name__ == "__main__":
    tests, in_order = Path(__file__).parent, "--in-order" in sys.argv
    for copy in ("first", "second"):
        database = (tests / f"{copy}.sql").read_text()
        _, right = run(database, (tests / "reference.sql").read_text())
        try:
            _, rows = run(database, Path("/app/query.sql").read_text())
        except (OSError, UnicodeDecodeError, sqlite3.Error) as error:
            sys.exit(f"On the {copy} copy of the database, /app/query.sql fails: {error}")
        if not same(right, rows, in_order):
            sys.exit(f"On the {copy} copy the right rows are\n{right}\nbut /app/query.sql gives\n{rows}")
    print("The rows are right on both copies of the database.")
