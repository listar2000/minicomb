"""Take a working feature out of a codebase, and make building it again a task with hidden tests."""

import asyncio
import hashlib
import io
import tarfile
import urllib.request
from collections import Counter
from pathlib import Path

from checks import (
    AUDIT,
    COVERAGE,
    FAILURES,
    FEATURE,
    LEAK,
    REVIEW,
    every_requirement_has_a_test,
    feature_is_cut_out,
    judges_each,
    make_task,
    needs_nothing_private,
    no_copy_is_left,
    original_passes_and_start_fails,
    reference,
    reference_lines,
    rest_still_works,
    statement_only_grows,
)

from minicomb import Agent, Reject, Workspace, json_matches, step, unchanged
from minicomb.harbor import Trials, solve

designer, tester, reviewer, cleaner = Agent("designer"), Agent("tester"), Agent("reviewer"), Agent("cleaner")
attacker, solver, judge = Agent("attacker"), Agent("solver"), Agent("judge")


def prompt(name: str) -> str:
    return (Path(__file__).parent / f"prompts/{name}.md").read_text()


@step(needs="source.json", makes=["task/", "audit.json", "measured.json"])
async def rebuild_feature(ws) -> dict:
    await fetch(ws)
    await design(ws)
    await write_tests(ws)
    await review_tests(ws)
    await clean_environment(ws)

    starts, references = await run_in_fresh_containers(ws)
    if starts > 0 or references < 4:
        raise Reject(f"consistency: the starting code passed {starts} of 2 runs, and the reference {references} of 4")
    leak = await look_for_leaks(ws)
    if leak["confirmed"]:
        raise Reject(f"leak: {leak['why']}")
    if faults := await audit_tests(ws):
        raise Reject(f"audit: {faults[0]}")
    measured, logs = await measure(ws)
    if measured["passed"] in (0, measured["trials"]):
        raise Reject(f"outcome: {measured['passed']} of {measured['trials']} trials passed, and it has to be mixed")
    if unsettled := await look_at_failures(ws, logs):
        raise Reject(f"failures: the statement does not settle what a test asks for: {unsettled[0]}")
    return {key: measured[key] for key in ("feature", "passed", "trials", "reference_lines", "tests")}


@step(needs="source.json", makes=["original/", "start/"])
async def fetch(ws):
    source = ws.json("source.json")
    request = urllib.request.Request(source["archive"], headers={"User-Agent": "minicomb-example"})

    def download() -> None:
        with urllib.request.urlopen(request, timeout=300) as response:
            data = response.read()
        if (found := hashlib.sha256(data).hexdigest()) != source["sha256"]:
            raise Reject(f"{source['archive']} has the SHA-256 {found}, and source.json says {source['sha256']}")
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            archive.extractall(ws.path / "archive", filter="data")

    await asyncio.to_thread(download)
    [folder] = (ws.path / "archive").iterdir()  # GitHub puts everything into one folder.
    ws.copy(folder, "original")
    ws.copy(folder, "start")
    ws.remove("archive/")


# 1. Task design


@step(makes=["start/", "setup.sh", "instruction.md", "feature.json"])
async def design(ws):
    await designer.work(
        ws,
        prompt("design"),
        makes=["setup.sh", "instruction.md", "feature.json"],
        until=[
            unchanged(ws, "source.json", "original/"),
            json_matches("feature.json", FEATURE),
            feature_is_cut_out,
            rest_still_works,
        ],
    )


# 2. Tests from execution, and the review of every assertion


@step(makes="tests/")
async def write_tests(ws):
    await tester.work(
        ws,
        prompt("tests"),
        makes=["tests/run.sh", "tests/coverage.json"],
        until=[
            unchanged(ws, "source.json", "original/", "start/", "setup.sh"),
            json_matches("feature.json", FEATURE),
            json_matches("tests/coverage.json", COVERAGE),
            (feature_is_cut_out, every_requirement_has_a_test),
            original_passes_and_start_fails,
        ],
    )


@step(makes=["tests/", "review.json", "instruction.md"])
async def review_tests(ws):
    await reviewer.work(
        ws,
        prompt("review"),
        makes="review.json",
        until=[
            unchanged(ws, "source.json", "original/", "start/", "setup.sh", "feature.json"),
            statement_only_grows.bind(before=ws.read("instruction.md")),
            json_matches("review.json", REVIEW),
            json_matches("tests/coverage.json", COVERAGE),
            (feature_is_cut_out, needs_nothing_private, every_requirement_has_a_test),
            original_passes_and_start_fails,
        ],
    )


# 3. The environment, and whether the outcome is always the same


@step(makes=["start/", "setup.sh"])
async def clean_environment(ws):
    await cleaner.work(
        ws,
        prompt("clean"),
        until=[
            unchanged(ws, "source.json", "original/", "instruction.md", "tests/", "review.json"),
            json_matches("feature.json", FEATURE),
            (feature_is_cut_out, every_requirement_has_a_test),
            (rest_still_works, no_copy_is_left),
            original_passes_and_start_fails,
        ],
    )


@step(makes="task/")
async def run_in_fresh_containers(ws) -> tuple[int, int]:
    """How many of two runs of the starting code pass, and how many of four runs of the reference."""
    make_task(ws)
    empty = ws.fork()
    empty.write("task/solution/solve.sh", "#!/bin/sh\n")
    starts = await solve(empty.at("task"), None, times=2)
    references = await solve(ws.at("task"), None, times=4)
    return starts.passes, references.passes


# 4. What solvers do with the task


async def ask_judge(ws, file: str, question: str, until: list, reading: dict[str, Workspace]) -> dict:
    """What the judge writes into `file`. It works on a copy, so it can change nothing else."""
    desk = ws.fork()
    await judge.work(desk, question, makes=file, until=until, reading=reading)
    ws.adopt(desk, file)
    return ws.json(file)


NO_REPORT = "\nYou tried this before and left no report. Write `/logs/artifacts/leaks.md`, also if you find nothing.\n"


@step(makes="leak.json")
async def look_for_leaks(ws) -> dict:
    """The attacker is a solver with another instruction, so it sees exactly what a solver sees."""
    probe = ws.fork()
    probe.write("task/instruction.md", prompt("attack") + "\n" + ws.read("task/instruction.md"))
    for _ in range(3):
        tried = await solve(probe.at("task"), attacker, times=1, replacements=1)
        [trial] = [trial for trial in tried.trials if trial.valid]
        attack = tried.logs.at(trial.folder.name)
        if any(attack.read_bytes(report).strip() for report in attack.files("artifacts/**/leaks.md")):
            break
        probe.write("task/instruction.md", probe.read("task/instruction.md") + NO_REPORT)
    else:
        raise Reject("leak: the attacker never wrote a report, so nobody knows whether there is one")
    return await ask_judge(ws, "leak.json", prompt("leak"), [json_matches("leak.json", LEAK)], {"attack": attack})


async def try_task(ws, times: int, replacements: int) -> tuple[Trials, dict[str, list[str]]]:
    """Have the solver try the task. The second value has the failed tests of each valid trial, also those without a
    result, because the solver's code may have crashed or stopped the tests."""
    tried = await solve(ws.at("task"), solver, times=times, replacements=replacements)
    failed = {}
    for name in [trial.folder.name for trial in tried.trials if trial.valid]:
        tests = tried.logs.json(f"{name}/verifier/tests.json")  # From the task's test.sh.
        if tests["unknown"] and not tests["silent"]:  # Tests that crash can leave half a name.
            raise Reject(
                f"tests: a trial of the solver has a result for {tests['unknown'][0]!r}, unknown to coverage.json"
            )
        failed[name] = tests["failed"] + tests["silent"]
    return tried, failed


@step(makes="audit.json")
async def audit_tests(ws) -> list[str]:
    """What is wrong with the tests, as four trials show it."""
    tried, failed = await try_task(ws, times=4, replacements=2)
    passed = {name: not tests for name, tests in failed.items()}
    each = judges_each.bind(file="audit.json", key="trial", names=list(passed))
    until = [json_matches("audit.json", AUDIT), each]
    audit = await ask_judge(ws, "audit.json", prompt("audit"), until, {"trials": tried.logs})
    return [
        f"{found['trial']} is a false {'positive' if passed[found['trial']] else 'negative'}: {found['why']}"
        for found in audit["trials"]
        if found["right"] != passed[found["trial"]]
    ] + [f"the test {found['test']!r} {found['kind']}: {found['why']}" for found in audit["test_faults"]]


@step(makes="measured.json")
async def measure(ws) -> tuple[dict, Workspace]:
    """How many of eight more trials pass, and what the trials left behind."""
    tried, failed = await try_task(ws, times=8, replacements=4)
    feature = ws.json("feature.json")
    measured = {
        "feature": feature["title"],
        "kind": feature["kind"],
        "reference_lines": reference_lines(ws),
        "reference_files": reference(ws),
        "tests": len(ws.json("tests/coverage.json")),
        "trials": tried.valid,
        "passed": tried.passes,
        "failed_tests": failed,
    }
    ws.write_json("measured.json", measured)
    return measured, tried.logs


@step
async def look_at_failures(ws, logs: Workspace) -> list[str]:
    """Ours. The tests that failed in two or more trials, although the solutions may be right."""
    failures = Counter(test for tests in ws.json("measured.json")["failed_tests"].values() for test in tests)
    repeated = [test for test, trials in failures.items() if trials > 1]
    if not repeated:
        return []
    each = judges_each.bind(file="failures.json", key="test", names=repeated)
    until = [json_matches("failures.json", FAILURES), each]
    question = prompt("failures") + "".join(f"- {test}\n" for test in repeated)
    answer = await ask_judge(ws, "failures.json", question, until, {"trials": logs})
    return [f"{found['test']}: {found['why']}" for found in answer["tests"] if found["other_reading"]]
