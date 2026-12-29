"""Run queries on a small SQLite database and compare what they return. Every task gets this file for its tests."""

import re
import sqlite3
import sys
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from unicodedata import normalize

SECONDS = 30
TOLERANCE = 0.01


@contextmanager
def loaded(script: str) -> Iterator[sqlite3.Connection]:
    """A database in memory that `script` has filled."""
    with closing(sqlite3.connect(":memory:")) as db:
        db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)  # A model wrote the SQL, so it must not open files.
        db.executescript(script)
        yield db


def fetch(db: sqlite3.Connection, query: str) -> tuple[list[str], list[tuple]]:
    """The columns and the rows that `query` returns. Raise `sqlite3.Error` for anything but one query that runs."""
    db.execute("PRAGMA query_only = ON")
    end = time.monotonic() + SECONDS
    db.set_progress_handler(lambda: time.monotonic() > end, 10_000)
    cursor = db.execute(query)
    if cursor.description is None:
        raise sqlite3.ProgrammingError("it is not a query that returns rows")
    return [column[0] for column in cursor.description], cursor.fetchall()


def run(script: str, query: str) -> tuple[list[str], list[tuple]]:
    """`fetch` from a new database that `script` has filled."""
    with loaded(script) as db:
        return fetch(db, query)


def same(right: list[tuple], rows: list[tuple], in_order: bool) -> bool:
    if len(right) != len(rows):
        return False
    if in_order:
        return all(map(_same_row, right, rows))
    partners: dict[int, int] = {}

    def pair(n: int, tried: set[int]) -> bool:
        """Find a partner for the right row `n`. A row that has taken it may have to find another one."""
        for m, row in enumerate(rows):
            if m not in tried and _same_row(right[n], row):
                tried.add(m)
                if m not in partners or pair(partners[m], tried):
                    partners[m] = n
                    return True
        return False

    return all(pair(n, set()) for n in range(len(right)))


def _same_row(right: tuple, row: tuple) -> bool:
    return len(right) == len(row) and all(map(_same_value, right, row))


def _same_value(right, value) -> bool:
    texts = [each for each in (right, value) if isinstance(each, str)]
    if len(texts) == 2:
        # An accented letter can be stored as one character or as two, and nobody can see which.
        return normalize("NFC", right) == normalize("NFC", value)
    if right == value:
        return True
    if any(re.match(r"0\d", text) for text in texts):
        return False  # '02139' is a code, but '90.00' is a number that was written as text.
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
