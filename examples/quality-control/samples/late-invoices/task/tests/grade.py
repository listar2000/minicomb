"""Run the query on both databases and compare the rows."""

import sqlite3
from pathlib import Path

query = Path("/app/answer.sql").read_text()
right = {
    "/app/ledger.db": [("Alder Dental", 700.0), ("Dogwood Studio", 600.0), ("Birch Bakery", 450.5)],
    "/tmp/next.db": [("Elm Electric", 1500.0), ("Alder Dental", 700.0), ("Birch Bakery", 500.0)],
}
Path("/tmp/next.db").unlink(missing_ok=True)
sqlite3.connect("/tmp/next.db").executescript(Path("/tests/next-quarter.sql").read_text())
for database, rows in right.items():
    found = [(name, round(amount, 2)) for name, amount in sqlite3.connect(database).execute(query)]
    assert found == rows, f"{database}: {found}"
