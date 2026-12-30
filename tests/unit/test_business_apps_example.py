"""The database of the example `business-apps`, and how its tasks are graded."""

import json
import re
import shlex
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
VERIFIER = """
import sqlite3


def verify_task_completion(initial_db_path, final_db_path, final_answer):
    [status] = sqlite3.connect(final_db_path).execute("SELECT status FROM claims WHERE id = 1").fetchone()
    return {"result": {"closed": "complete", "open": "others"}[status]}
"""


@pytest.mark.parametrize(
    ("data", "told"),
    [
        (DATA, ""),
        (DATA.replace("INTO notes (id)", "INTO bills (id)"), "1 of 3 statements fail"),
        (DATA.replace("'open'", "'o'pen'"), "1 of 3 INSERTs are lost"),
        ("INSERT INTO claims (id, status) VALUES (1, 'open'), (2, 'open');", "1 statements write several records"),
        (DATA.replace("INSERT INTO notes (id) VALUES (1);", ""), "leaves these tables empty: notes"),
    ],
)
async def test_no_record_of_an_app_is_lost_in_silence(problems, load_example, data, told):
    load_example("business-apps")
    loads = sys.modules["checks"].loads.bind(file="data.sql", max_failed=0.1)
    files = {"app/build.py": (EXAMPLE / "app/build.py").read_text(), "app/schema.sql": SCHEMA, "app/data.sql": data}

    found = await problems(files, loads)

    assert told in found and bool(told) == bool(found)


@pytest.mark.parametrize(("status", "reward"), [("closed", "1\n"), ("open", "0\n"), ("odd", None)])
def test_a_verifier_that_breaks_off_gives_no_reward(tmp_path, status, reward):
    write_files(tmp_path, {"verify.py": VERIFIER, "answer.json": json.dumps({"id": 1})})
    for name in ("initial.sqlite", "db.sqlite"):
        with sqlite3.connect(tmp_path / name) as database:
            database.executescript(SCHEMA + DATA)
            database.execute("UPDATE claims SET status = ? WHERE id = 1", (status,))
    script = (EXAMPLE / "task/tests/test.sh").read_text()
    (tmp_path / "grade.py").write_text((EXAMPLE / "task/tests/grade.py").read_text())
    here = dict.fromkeys(("/tests", "/srv/app", "/work", "/logs/verifier"), shlex.quote(str(tmp_path)))
    here["python3"] = shlex.quote(sys.executable)
    script = re.sub("|".join(here), lambda found: here[found[0]], script)

    subprocess.run(["bash", "-c", script], check=False, capture_output=True)

    given = tmp_path / "reward.txt"
    assert (given.read_text() if given.exists() else None) == reward
