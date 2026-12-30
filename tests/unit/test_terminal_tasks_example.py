"""The example `terminal-tasks` still runs on this version of minicomb, with scripted agents in place of real ones."""

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path
from xml.etree.ElementTree import Element, ElementTree, SubElement

import pytest

from tests.support.world import score

EXAMPLE = Path(__file__).parents[2] / "examples" / "terminal-tasks"
THREAD = json.loads((EXAMPLE / "items/month-old-mail/thread.json").read_text())
LABELS = {
    **dict.fromkeys(("why", "category", "execution"), "A text."),
    **dict.fromkeys(("scriptable", "terminal_compatible", "verifiable", "linux_in_docker"), True),
    **{"task_type": "repair", "complexity": "moderate", "environment": [], "needs": [], "best_answer": 1},
}
TESTS = "\n".join(f"def test_{number}():\n    assert True\n" for number in range(5))
REFUSES_ALL, ACCEPTS_ALL = f"# refuses all\n{TESTS}", f"# accepts all\n{TESTS}"
SPECIFICATION = "# A specification"
UNFINISHED = {"task/tests/test_outputs.py": "def test_it(): ...", "task/environment/site.db": b"\xff\xfe"}


@pytest.fixture
def pipeline(load_example):
    return load_example("terminal-tasks")


def script(world, *, labels=LABELS, tier=2, passes=(8, 6, 5), verdicts=None, slips=None):
    """An author who repairs what it hears of, a judge who is content, and a solver who passes each variant so many
    times, over both rounds. `verdicts` say why it failed at a variant, if not because that is hard. `slips` are the
    files that the author gets wrong at first, by the name of the prompt."""
    slips = {"build": UNFINISHED} if slips is None else slips
    stage = ""

    def author(reply):
        nonlocal stage
        if reply.number == 1:
            names = ("rewrite", "build", "evolve", "harden")
            stage = next(name for name in names if (EXAMPLE / f"prompts/{name}.md").read_text() in reply.message)
        right = {
            "rewrite": {"spec.md": SPECIFICATION},
            "build": {
                "task/instruction.md": "Variant 1: the site is down.",
                "task/solution/solve.sh": "#!/bin/bash\ntrue\n",
                "task/tests/test_outputs.py": TESTS,
                "task/environment/site.db": "text",
            },
            "evolve": {
                "variants/2.md": "Variant 2: the site is down.",
                "variants/3.md": "Variant 3: it is down.",
                "task/tests/test_outputs.py": TESTS,
            },
            "harden": {"spec.md": f"{SPECIFICATION} that is harder\n{summary(reply)}"},
        }[stage]
        wrong = slips.get(stage, {}) if reply.number == 1 else {}
        for name, content in (right | wrong).items():
            path = reply.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content if isinstance(content, bytes) else content.encode())

    def summary(reply):
        path = reply.reading / "trials/summary.md"
        return path.read_text() if path.exists() else ""

    def judge(request):
        asked = request.messages[-1].text
        if "best_answer" in asked:
            return labels
        if "testable" in asked:
            told = score(tier, ("spec.md", "A specification"), why="The port is missing.")
            return dict.fromkeys(("testable", "complete", "clear"), told)
        if "coherent" in asked:
            told = score(3, ("spec.md", "A specification"), why="No test looks if the site still runs.")
            return dict.fromkeys(("coherent", "clean", "long"), score(4, ("spec.md", "A specification"))) | {
                "tested": told
            }
        names = ("same_goal", "fewer_hints", "fair", "unified", "strict")
        return dict.fromkeys(names, score(3, ("variants/3.md", "it is down"), why="A test leans on one wording."))

    left = list(passes)

    def trial(run):
        if run.solver is None:
            suite = (run.task / "tests/test_outputs.py").read_text()
            solved = "true" in (run.task / "solution/solve.sh").read_text() or "accepts all" in suite
            return int(solved and "refuses all" not in suite)
        variant = number_of(run.task / "instruction.md")
        left[variant - 1] -= 1
        return 1 if left[variant - 1] >= 0 else 0

    def investigator(reply):
        variant = number_of(reply.folder / "task/instruction.md")
        return {"why": "A test wants a name.", "verdict": (verdicts or {}).get(variant, "hard")}

    def number_of(instruction):
        return int(instruction.read_text()[len("Variant ")])

    world.agent("author", author)
    world.llm("judge", judge)
    world.agent("investigator", investigator)
    world.agent("solver")
    world.trials(trial)


async def test_terminal_tasks_makes_a_simple_task_harder_and_keeps_the_hardest_fair_variant(world, pipeline):
    script(world, verdicts={3: "flaw_in_wording"})
    item = await world.run_one(pipeline.terminal_task, {"thread.json": THREAD})

    assert item.status == "done", item.reason
    repair = world.replies("author")[2].message
    assert "environment/site.db is not UTF-8 text" in repair
    assert "1 test functions" in repair
    assert item.value["chosen"] == 2, "variant 3 is solved less often, but because of a flaw in its wording"
    assert item.value["pass_rate"] == 0.5
    assert (item.value["round"], item.value["build_attempts"], item.value["evolve_attempts"]) == (2, 2, 1)
    assert item.files["task/instruction.md"].startswith("Variant 2")
    told = item.files["task/SOURCE.md"]
    assert "It is under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)." in told
    assert (
        "by [HBruijn](https://serverfault.com/users/37681/hbruijn), "
        "[CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/)"
    ) in told


async def test_terminal_tasks_prefers_fewer_hints_when_two_variants_are_equally_hard(world, pipeline):
    script(world, passes=(3, 2, 2))
    item = await world.run_one(pipeline.terminal_task, {"thread.json": THREAD})

    assert item.value["chosen"] == 3


@pytest.mark.parametrize(
    ("stage", "file", "content", "problem"),
    [
        *(
            (stage, "task/tests/test_outputs.py", REFUSES_ALL, "own solution got a reward of 0")
            for stage in ("build", "evolve")
        ),
        *((stage, "task/tests/test_outputs.py", ACCEPTS_ALL, "does nothing") for stage in ("build", "evolve")),
        ("build", "task/environment/site.db", "\u9ce5" * 60_000, "task/ has 182 KB of files"),
        ("harden", "spec.md", SPECIFICATION, "spec.md is as it was"),
    ],
)
async def test_terminal_tasks_sends_a_mistake_back_to_the_author(world, pipeline, stage, file, content, problem):
    script(world, slips={stage: {file: content}})
    item = await world.run_one(pipeline.terminal_task, {"thread.json": THREAD})

    assert item.status == "done", item.reason
    repairs = [reply.message for reply in world.replies("author") if reply.number > 1]
    assert repairs
    assert all(problem in repair for repair in repairs)


async def test_terminal_tasks_keeps_what_the_author_adds_beside_the_tests_but_not_another_test_sh(world, pipeline):
    script(world, slips={"build": {"task/tests/expected.json": "{}", "task/tests/test.sh": "echo 1"}})
    item = await world.run_one(pipeline.terminal_task, {"thread.json": THREAD})

    assert item.files["task/tests/expected.json"] == "{}"
    assert item.files["task/tests/test.sh"] == (EXAMPLE / "template/tests/test.sh").read_text()


async def test_terminal_tasks_gives_the_author_what_the_judge_found_and_the_trials_of_the_chosen_variant(
    world, pipeline
):
    script(world, passes=(8, 6, 0), verdicts={3: "flaw_in_wording"})
    await world.run_one(pipeline.terminal_task, {"thread.json": THREAD})

    build, _, evolve, harden = world.replies("author")[1:5]
    assert "- complete, 2 of 3: The port is missing." in build.message
    assert "- tested, 3 of 4: No test looks if the site still runs." in evolve.message
    assert "coherent" not in evolve.message, "it got full points"
    assert "- fair, 3 of 4: A test leans on one wording." in harden.message
    asked = [request.messages[0].text for request in world.requests("judge")]
    [harder] = [text for text in asked if "testable" in text and "is harder" in text]
    assert "4 of 4 trials passed" in harder, "variant 3 was dropped, so its failures say nothing"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (
            {"labels": LABELS | {"complexity": "trivial", "needs": ["init_system"]}},
            "it needs init_system; it is trivial",
        ),
        ({"tier": 1}, "tier did not pass"),
        ({"passes": (8, 8, 8)}, "the task is too simple"),
        ({"passes": (8, 8, 7), "verdicts": {3: "flaw_in_wording"}}, "every fair variant was solved every time"),
        ({"passes": (3, 2, 0), "verdicts": dict.fromkeys((1, 2, 3), "flaw_in_wording")}, "a flaw in its wording"),
        ({"passes": (3, 4, 3), "verdicts": {3: "flaw_in_task"}}, "the environment have a flaw: A test wants a name."),
    ],
)
async def test_terminal_tasks_rejects_at_each_filter(world, pipeline, change, reason):
    script(world, **change)
    item = await world.run_one(pipeline.terminal_task, {"thread.json": THREAD})

    assert item.status == "rejected", item.reason
    assert reason in item.reason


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
