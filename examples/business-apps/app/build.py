"""Make the app's database from schema.sql and data.sql, twice: db.sqlite, which the app changes, and initial.sqlite.

A statement that fails is left out. Print how many were loaded, what failed, how many wrote several records at once, and
how many records each table of the finished file has.
"""

import json
import re
import shutil
import sqlite3
from pathlib import Path

HERE = Path(__file__).parent


def statements(sql: str):
    statement = ""
    for piece in re.split("(?<=;)", sql):
        statement += piece
        if sqlite3.complete_statement(statement):  # Not at a semicolon in a text or a trigger.
            yield statement.strip()
            statement = ""
    if statement.strip():  # The last one may lack its semicolon.
        yield statement.strip()


initial = HERE / "initial.sqlite"
initial.unlink(missing_ok=True)
database = sqlite3.connect(initial, isolation_level=None)
database.execute("PRAGMA foreign_keys = ON")
report = {}
for file in ("schema.sql", "data.sql"):
    loaded, failed, bulk = 0, [], 0
    for statement in statements((HERE / file).read_text() if (HERE / file).exists() else ""):
        try:
            bulk += database.execute(statement).rowcount > 1
            loaded += 1
        except sqlite3.Error as error:
            failed.append(f"{error}, in: {statement[:300]}")
    report[file] = {"loaded": loaded, "failed": failed, "bulk": bulk}
database.close()  # What was not committed is lost now.
database = sqlite3.connect(initial)
tables = [name for (name,) in database.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
report["records"] = {
    name: database.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
    for name in tables
    if not name.startswith("sqlite_")
}
database.close()
shutil.copy(initial, HERE / "db.sqlite")
print(json.dumps(report, indent=1))
