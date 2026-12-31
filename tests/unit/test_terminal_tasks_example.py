"""What code decides in the example `terminal-tasks`, and how its tasks count tests."""

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path
from xml.etree.ElementTree import Element, ElementTree, SubElement

import pytest

from minicomb import Report
from minicomb.pipeline.checks import CheckResult

EXAMPLE = Path(__file__).parents[2] / "examples" / "terminal-tasks"
TESTS = "\n".join(f"def test_{number}():\n    assert True\n" for number in range(5))


@pytest.fixture
def pipeline(load_example):
    return load_example("terminal-tasks")


@pytest.mark.parametrize(
    ("file", "content", "told"),
    [
        ("tests/test_outputs.py", TESTS, ""),
        ("tests/test_outputs.py", "def test_it(): ...", "1 test functions"),
        ("tests/test_outputs.py", "def", "is not valid Python"),
        ("environment/site.db", b"\xff\xfe", "site.db is not UTF-8 text"),
        ("environment/site.db", "\u9ce5" * 60_000, "task/ has 180 KB of files"),
    ],
)
async def test_a_task_is_short_plain_text_with_five_to_ten_tests(problems, pipeline, file, content, told):
    checks = sys.modules["checks"]
    files = {"tests/test_outputs.py": TESTS, file: content}

    found = await problems(files, checks.is_plain_text, checks.has_five_to_ten_tests)

    assert told in found and bool(told) == bool(found)


def test_the_author_hears_only_of_criteria_that_lack_points(pipeline):
    scores, reasons = {"clear": 3, "complete": 2}, {"clear": "It is.", "complete": "The port is missing."}
    judged = CheckResult("tier", True, scores=scores, reasons=reasons, out_of=3)

    told = sys.modules["checks"].remarks(Report((judged, CheckResult("is_plain_text", True))))

    assert "- complete, 2 of 3: The port is missing." in told and "clear" not in told
    assert sys.modules["checks"].remarks(Report(())) == ""


@pytest.mark.parametrize(
    ("rates", "flawed", "chosen"),
    [((1.0, 0.5, 0.25), 3, 2), ((0.5, 0.25, 0.25), None, 3), ((0.0,), 1, None)],
    ids=["a flaw is no difficulty", "fewer hints of two as hard", "none is fair"],
)
def test_the_hardest_fair_variant_is_chosen(pipeline, rates, flawed, chosen):
    tried = [{"variant": number, "pass_rate": rate} for number, rate in enumerate(rates, 1)]
    for one in tried:
        if one["variant"] == flawed:
            one["failures"] = "flaw_in_wording"

    best = sys.modules["checks"].choose(tried)

    assert (best and best["variant"]) == chosen


@pytest.mark.parametrize(
    ("body", "reward"), [("assert True", "1"), ("assert False", "0"), ("pytest.skip('the site is down')", "0")]
)
def test_terminal_tasks_counts_a_skipped_test_as_a_failure(tmp_path, body, reward):
    (tmp_path / "test_outputs.py").write_text(f"import pytest\n\n\n{TESTS}\n\ndef test_last():\n    {body}\n")
    command = (EXAMPLE / "template/tests/test.sh").read_text()
    command = command.replace("/logs/", f"{tmp_path}/logs/").replace("/tests/", f"{tmp_path}/")
    path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"  # test.sh needs a python3 with pytest
    subprocess.run(["bash", "-c", command], check=True, capture_output=True, env={**os.environ, "PATH": path})

    assert (tmp_path / "logs/verifier/reward.txt").read_text().strip() == reward


def test_terminal_tasks_picks_threads_from_a_dump(tmp_path, pipeline):
    question = {"PostTypeId": 1, "Score": 10, "Tags": "|linux|", "Title": "Why won't it stop?", "Body": "<p>Help</p>"}
    question |= {"AcceptedAnswerId": 21, "OwnerUserId": 1, "ContentLicense": "CC BY-SA 2.5"}
    answer = {"PostTypeId": 2, "ParentId": 30, "Score": 1, "Body": "<p>So</p>", "ContentLicense": "CC BY-SA 4.0"}
    posts = [
        answer | {"Id": 20, "Score": 9, "OwnerDisplayName": "wren"},  # who has left, and before the question
        question | {"Id": 30},
        question | {"Id": 31, "Score": 9},
        question | {"Id": 32, "Tags": "|windows|"},
        question | {"Id": 33, "Body": "x" * 6000},
        {name: value for name, value in question.items() if name != "AcceptedAnswerId"} | {"Id": 34},
        answer | {"Id": 21, "OwnerUserId": 1},
        *(answer | {"Id": 21, "ParentId": number} for number in (31, 32, 33, 34)),
        *(answer | {"Id": number, "Score": 0} for number in (22, 23)),
    ]
    for name, rows in {"Posts": posts, "Users": [{"Id": 1, "DisplayName": "Grey Heron"}]}.items():
        root = Element(name.lower())
        for row in rows:
            SubElement(root, "row", {key: str(value) for key, value in row.items()})
        ElementTree(root).write(tmp_path / f"{name}.xml")

    importlib.import_module("threads").main(tmp_path, tmp_path / "threads")

    [file] = tmp_path.glob("threads/*/thread.json")
    assert file.parent.name == "30"
    thread = json.loads(file.read_text())
    link = "https://serverfault.com/questions/30/why-wont-it-stop"
    assert thread["question"] == {
        "link": link,
        "author": "Grey Heron",
        "author_link": "https://serverfault.com/users/1/grey-heron",
        "licence": "CC BY-SA 2.5",
        "score": 10,
        "text": "<p>Help</p>",
    }
    assert [answer["link"] for answer in thread["answers"]] == [f"{link}/{n}#{n}" for n in (21, 20, 22)]
    assert [answer["accepted"] for answer in thread["answers"]] == [True, False, False]
    assert "author_link" not in thread["answers"][1]
    assert "/20#20 by wren, [CC BY-SA 4.0]" in pipeline.source(thread)
    assert "on Server Fault, a site of the Stack Exchange network, and is" in pipeline.source(thread)
    thread["question"]["link"] = "https://forum.example.org/t/7"
    assert "on forum.example.org, and is" in pipeline.source(thread)
