"""What the checks of the example `cloud-task-program-construction` refuse."""

import sys
from pathlib import Path

import pytest

from minicomb.harbor import Trial, Trials
from tests.support.world import write_files

PLAN = {"profile": "native-elf-floci", "build_mode": "source", "engines": []}


@pytest.fixture
def example(load_example):
    return load_example("cloud-task-program-construction")


def test_a_program_in_several_parts_is_refused(example, tmp_path):
    program_problems = sys.modules["reference"].program_problems
    parts = {"program": "\x7fELF the program", "helper": "#!/bin/sh", "data.json": "{}", "link": Path("program")}
    write_files(tmp_path / "built", parts)
    problems = [*program_problems(tmp_path / "built", PLAN, {})]
    assert len(problems) == 2 and "helper: " in problems[0] and "link: " in problems[1]
    assert [*program_problems(tmp_path / "nothing", PLAN, {})] == ["native-elf-floci requires an ELF program"]


@pytest.mark.parametrize("reward", [1.0, 0.0])
async def test_the_probe_keeps_the_trial_logs_and_shows_what_failed(example, world, reward):
    reference = sys.modules["reference"]
    log = "Connected" if reward else "Connection refused"
    kept = "preparation-runs/1/probe"

    async def use(ws):
        trials = Trials((Trial(None, Path("trial-1")), Trial(reward, Path("trial-2"))), ws.version)
        problems = await reference.keep_probe_logs(ws, trials, kept)
        assert await ws.read(f"{kept}/verifier/probe.log") == log
        if reward:
            assert problems == []
        else:
            [problem] = problems
            assert log in problem

    await world.in_step(use, {"trial-1/verifier/probe.log": "Interrupted", "trial-2/verifier/probe.log": log})


@pytest.mark.parametrize(
    ("files", "told"),
    [
        ({"harness.py": ""}, "Write test_*.py modules"),
        ({"test_cli.py": "def broken(:"}, "test_cli.py: the verifier cannot run"),
        ({"test_cli.py": "def test_it(): pass"}, ""),
    ],
)
async def test_tests_have_to_be_there_and_to_parse(example, problems, files, told):
    found = await problems(files, example.tests_parse)
    assert told in found and bool(told) == bool(found)


async def test_the_task_keeps_the_tests_without_compiled_python(example, world):
    files = {
        "seed.json": {"repository": "repo", "commit": "abc"},
        "preparation.json": PLAN,
        "preparation/runtime.sh": "",
        "reference/program": "program",
        "reference/lib/app.pyc": "compiled",
        "public-docs/interface.md": "Guide",
        "task/tests/test_cli.py": "def test_it(): pass",
        "task/tests/__pycache__/test_cli.cpython-312.pyc": "compiled",
        "task/tests/helper.pyc": "compiled",
        "evidence/helper.pyc": "compiled",
    }
    item = await world.in_step(example.scaffold, files)
    assert "task/tests/test_cli.py" in item.files
    assert {name for name in item.files if name.endswith(".pyc")} == {
        "evidence/helper.pyc",
        "reference/lib/app.pyc",
        "task/environment/reference/lib/app.pyc",
        "task/solution/reference/lib/app.pyc",
    }


REPORT = '<testsuite><testcase classname="test_cli" name="test_it">{}</testcase></testsuite>'


@pytest.mark.parametrize(
    ("case", "reward", "result", "told"),
    [
        ("reference-1", 1.0, "", None),
        ("reference-1", 0.0, "<failure/>", "expected reward 1, got 0.0"),
        ("reference-1", 1.0, "<skipped/>", "no failures, errors or skipped cases"),
        ("empty-error", 0.0, "<failure/>", None),
        ("empty-error", 1.0, "", "expected a reward in [0, 1), got 1.0"),
        ("delegate", None, "", "expected a reward in [0, 1), got None"),
    ],
)
def test_only_the_real_program_may_pass_the_tests(example, case, reward, result, told):
    qualification = sys.modules["qualification"]
    tests = qualification.case_results(REPORT.format(result).encode())
    found = qualification.misjudged(case, reward, tests)
    assert found is None if told is None else told in found
