"""`examples/cloud-task-program-construction` from a program to a task, with scripted agents, builds and trials."""

import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from minicomb.protocols import ExecResult
from tests.support.world import score, write_files

SEED = {
    "seed.json": {"repository": "https://example.com/tool", "commit": "abc123", "task_name": "vault-tool"},
    "seed.md": "A tool that keeps secrets.",
}
PLAN = {
    "decision": "ready",
    "profile": "native-elf-floci",
    "build_mode": "source",
    "engines": [],
    "reason": "It builds.",
    "handoff": "Call it with AWS_ENDPOINT_URL.",
}
PROGRAM = "\x7fELF the program"
TEST = "from harness import run_program\n\ndef test_it():\n    assert run_program(['get']).returncode == 0\n"
DRAFT = {
    "task/instruction.md": "Rebuild /reference/program.",
    "task/tests/test_cli.py": TEST,
    "curation.md": "It has one test.",
}


def prepared(plan: dict = PLAN, **recipes: str) -> dict:
    scripts = {name: recipes.get(name, "true") + "\n" for name in ("dependencies", "build", "runtime", "probe")}
    return {
        "preparation.json": plan,
        "public-docs/interface.md": "Call /reference/program.",
        **{f"preparation/{name}.sh": script for name, script in scripts.items()},
    }


def verdict(reply, **failed: str) -> dict:
    """A pass on each criterion of the rubric that the message asks about, except for those in `failed`."""
    quote, names = ("preparation.json", "It builds."), ["faithful_reference", "substantive_preview"]
    if "discoverability" in reply.message:
        quote = ("curation.md", "one test")
        names = ["native_fidelity", "scope_adequacy", "assertion_strength", "discoverability_and_packaging"]
    return {name: score(int(name not in failed), quote, why=failed.get(name, "Fine.")) for name in names}


def trial(run, beaten: str = "nothing") -> float:
    """The probe and the real program work unless their files say otherwise, and only `beaten` gets past the tests."""
    if "reference-preparation" in (run.task / "task.toml").read_text():
        fine = "false" not in (run.task / "environment/recipes/probe.sh").read_text()
        assert (run.task / "environment/reference/program").read_text() == PROGRAM
        logs = {"command-status.txt": "0" if fine else "7", "probe.log": "the key was not found"}
        write_files(run.folder / "verifier", logs)
        return float(fine)
    solution = (run.task / "solution/solve.sh").read_text()
    if "/solution/reference" in solution:
        assert (run.task / "solution/reference/program").read_text() == PROGRAM
        fine = "== 0" in (run.task / "tests/test_cli.py").read_text()
    else:
        assert not (run.task / "solution/reference").exists()
        assert "control-fail-fast.py" in (run.task / "tests/test.sh").read_text()
        fine = beaten in solution
    result = "" if fine else '<failure message="exit status 0">assert 0 == 1</failure>'
    report = f'<testsuite><testcase classname="test_cli" name="test_it">{result}</testcase></testsuite>'
    write_files(run.folder, {"verifier/results.xml": report, "artifacts/app/program": PROGRAM})
    return float(fine)


@pytest.fixture
def pipeline(world, load_example, monkeypatch):
    """The example, with `builds`: the build recipe of each sandbox that it opened to build the program."""
    example, builds = load_example("cloud-task-program-construction"), []

    def publish(seed: dict, folder: Path, *, user_agent: str) -> None:
        write_files(folder, {"provenance.json": "{}", "legal/LICENSE": "MIT", "source/main.go": "package main"})
        (folder / "upstream-docs").mkdir()  # This seed names no manuals.

    @asynccontextmanager
    async def open_sandbox(name, *, build, **_):
        """A sandbox in which a build works unless its recipe says `false`."""
        builds.append((build / "preparation/build.sh").read_text())
        assert (build / "tools/source_workspace.py").exists() and (build / "Dockerfile").exists()
        broken = "false" in builds[-1]

        async def exec(command):
            return ExecResult(exit_code=int(broken), stdout="", stderr="")

        async def download(source, target):
            made = {"program": PROGRAM} if source == "/payload" else {"build.log": "error: no compiler"}
            write_files(Path(target), made)

        yield SimpleNamespace(exec=exec, download=download)

    monkeypatch.setattr(example, "publish", publish)
    monkeypatch.setattr("reference.open_sandbox", open_sandbox)
    world.agent("preparer", lambda reply: write_files(reply.folder, prepared()))
    world.agent("curator", lambda reply: write_files(reply.folder, DRAFT))
    world.agent("judge", verdict)
    world.trials(trial)
    return SimpleNamespace(run=example.program_construction, runtime=example.RUNTIME, builds=builds)


async def test_a_program_becomes_a_task(world, pipeline):
    def preparer(reply):
        if reply.number == 2:
            assert "no compiler" in reply.message and reply.exists("preparation-runs/1/build/build.log")
        if reply.number == 3:
            assert "the key was not found" in reply.message and reply.read("reference/program") == PROGRAM
        recipes = [{"build": "false"}, {"probe": "false"}, {}]
        write_files(reply.folder, prepared(**recipes[reply.number - 1]) | {"seed.json": "{}"})

    def begin(reply):
        assert PLAN["handoff"] in reply.message and reply.exists("tools/preview.py")
        wrong = {"task/tests/test_cli.py": "def broken(:", "task/tests/verify.py": "pass", "reference/program": "mine"}
        write_files(reply.folder, DRAFT | wrong | {"task/tests/data/LICENSE": "Apache"})

    def repair_syntax(reply):
        assert "test_cli.py" in reply.message and "reference/program" in reply.message
        reply.write("task/tests/test_cli.py", TEST.replace("== 0", "== 1"))

    def answer_the_judge(reply):
        assert "Weak." in reply.message and json.loads(reply.read("review.json"))["number"] == 1
        reply.write("curation.md", "It has one test. It looks at the status.")

    def repair_the_test(reply):
        assert "reference-1: expected reward 1, got 0" in reply.message and "assert 0 == 1" in reply.message
        assert "empty" not in reply.message
        reply.write("task/tests/test_cli.py", TEST)

    def judge(reply):
        first = "discoverability" in reply.message and not reply.exists("review.json")
        return verdict(reply, **({"assertion_strength": "Weak."} if first else {}))

    drafts = [begin, repair_syntax, answer_the_judge, repair_the_test]
    world.agent("preparer", preparer)
    world.agent("curator", lambda reply: drafts.pop(0)(reply))
    world.agent("judge", judge)
    world.limits = {"attempts": 4}
    # The program was built and its task begun before the run was stopped, so neither is paid for again.
    await world.interrupt(pipeline.run, {"item": SEED}, agent="curator", reply=3)
    item = await world.run_one(pipeline.run, SEED)

    assert item.status == "done", (item.reason, item.problems)
    assert item.value == {"status": "valid", "attempts": 4, "tests": 1}
    assert pipeline.builds == ["false\n", "true\n"], "a repair of the probe builds nothing again"
    assert len(world.replies("preparer")) == 3 and drafts == []
    assert {name.split("/")[0] for name in item.files} == {"export"}
    task = {name.removeprefix("export/task/"): text for name, text in item.files.items() if "/task/" in name}
    assert task["tests/verify.py"] == (pipeline.runtime / "task/verify.py").read_text()
    assert task["environment/reference/program"] == PROGRAM and task["tests/test_cli.py"] == TEST
    assert "MIT" in task["ATTRIBUTION.md"] and "Apache" in task["ATTRIBUTION.md"]
    assert not [name for name in task if "LICENSE" in name]
    record = json.loads(item.files["export/record.json"])
    assert (record["task_name"], record["status"]) == ("program-construction/vault-tool", "valid")


async def test_a_program_that_cannot_run_here_ends_with_a_reason(world, pipeline):
    plan = {**PLAN, "decision": "unsupported", "reason": "It builds. It is Java."}
    world.agent("preparer", lambda reply: write_files(reply.folder, prepared(plan)))
    item = await world.run_one(pipeline.run, SEED)

    assert (item.status, item.value) == ("done", {"status": "unsupported_reference", "reason": plan["reason"]})
    assert item.files.keys() == {"export/record.json"}
    assert not world.trial_runs and not world.replies("curator") and not pipeline.builds


async def test_tests_that_an_empty_program_passes_are_rejected(world, pipeline):
    world.limits = {"attempts": 1}
    world.trials(lambda run: trial(run, beaten="exit 1"))
    item = await world.run_one(pipeline.run, SEED)

    assert item.status == "rejected" and len(item.problems) == 1
    assert "empty-error: expected a reward in [0, 1), got 1.0" in item.problems[0]


async def test_a_program_in_several_parts_is_refused(world, pipeline, tmp_path):
    from reference import program_problems

    write_files(
        tmp_path / "built", {"program": PROGRAM, "helper": "#!/bin/sh", "data.json": "{}", "link": Path("program")}
    )
    problems = [*program_problems(tmp_path / "built", PLAN, {})]
    assert len(problems) == 2 and "helper: " in problems[0] and "link: " in problems[1]
    assert [*program_problems(tmp_path / "nothing", PLAN, {})] == ["native-elf-floci requires an ELF program"]
