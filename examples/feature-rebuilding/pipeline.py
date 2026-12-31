"""Take a working feature out of a codebase, and make building it again a task with hidden tests."""

import hashlib
import json
import re
from asyncio import gather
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

from minicomb import Agent, Reject, Version, json_matches, step
from minicomb.components import prompts
from minicomb.harbor import Trials, solve

designer, tester, reviewer, cleaner = Agent("designer"), Agent("tester"), Agent("reviewer"), Agent("cleaner")
attacker, solver, judge = Agent("attacker"), Agent("solver"), Agent("judge")

prompt = prompts(Path(__file__).parent / "prompts")


@step(input="source.json", writes=["task-*/", "audit.json", "measured.json"])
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
    await ws.copy("task", await folder_name(ws, measured["feature"]))
    return {key: measured[key] for key in ("feature", "passed", "trials", "reference_lines", "tests")}


async def folder_name(ws, title: str) -> str:
    """The name of the finished task in `task/`. Its end comes from the files, so equal titles do not clash."""
    words = re.findall(r"[a-z0-9]+", title.lower())
    files = json.dumps(await ws.at("task").hashes(), sort_keys=True)
    return "-".join(["task", *words])[:50].rstrip("-") + "-" + hashlib.sha256(files.encode()).hexdigest()[:8]


FETCH = """\
set -e
curl -fsSL --retry 3 "$ADDRESS" -o code.tar.gz
echo "$SHA256  code.tar.gz" | sha256sum --check || exit 3
mkdir original
tar -xzf code.tar.gz -C original --strip-components=1  # GitHub puts everything into one folder.
cp -a original start
"""


@step
async def fetch(ws):
    source = await ws.json("source.json")
    about = {"ADDRESS": source["archive"], "SHA256": source["sha256"]}
    ran = await ws.run(FETCH, writes=["original/", "start/"], env=about, timeout_s=600)
    if ran.exit_code == 3:
        raise Reject(f"{source['archive']} does not have the SHA-256 that source.json says")
    if ran.exit_code:
        raise RuntimeError(f"{source['archive']} did not arrive:\n{ran.stderr}")


# 1. Task design


@step
async def design(ws):
    await designer.work(
        ws,
        prompt("design"),
        writes=["start/", "setup.sh", "instruction.md", "feature.json"],
        until=[json_matches("feature.json", FEATURE), feature_is_cut_out, rest_still_works],
    )


# 2. Tests from execution, and the review of every assertion


@step
async def write_tests(ws):
    await tester.work(
        ws,
        prompt("tests"),
        writes=["tests/", "tests/run.sh", "instruction.md", "feature.json"],
        until=[
            json_matches("feature.json", FEATURE),
            json_matches("tests/coverage.json", COVERAGE),
            (feature_is_cut_out, every_requirement_has_a_test),
            original_passes_and_start_fails,
        ],
    )


@step
async def review_tests(ws):
    await reviewer.work(
        ws,
        prompt("review"),
        writes=["tests/", "review.json", "instruction.md"],
        until=[
            statement_only_grows.bind(before=await ws.read("instruction.md")),
            json_matches("review.json", REVIEW),
            json_matches("tests/coverage.json", COVERAGE),
            (feature_is_cut_out, needs_nothing_private, every_requirement_has_a_test),
            original_passes_and_start_fails,
        ],
    )


# 3. The environment, and whether the outcome is always the same


@step
async def clean_environment(ws):
    await cleaner.work(
        ws,
        prompt("clean"),
        writes=["start/", "setup.sh", "feature.json"],
        until=[
            json_matches("feature.json", FEATURE),
            (feature_is_cut_out, every_requirement_has_a_test),
            (rest_still_works, no_copy_is_left),
            original_passes_and_start_fails,
        ],
    )


@step(writes="task/")
async def run_in_fresh_containers(ws) -> tuple[int, int]:
    """How many of two runs of the starting code pass, and how many of four runs of the reference."""
    await make_task(ws)
    empty = ws.fork()
    await empty.write("task/solution/solve.sh", "#!/bin/sh\n")
    starts, references = await gather(solve(empty.at("task"), None, times=2), solve(ws.at("task"), None, times=4))
    return starts.passes, references.passes


# 4. What solvers do with the task


async def ask_judge(ws, file: str, question: str, until: list, reading: dict[str, Version]) -> dict:
    await judge.work(ws, question, writes=file, until=until, reading=reading)
    return await ws.json(file)


NO_REPORT = "\nYou tried this before and left no report. Write `/logs/artifacts/leaks.md`, also if you find nothing.\n"


@step(writes="leak.json")
async def look_for_leaks(ws) -> dict:
    """The attacker is a solver with another instruction, so it sees exactly what a solver sees."""
    probe = ws.fork()
    question = prompt("attack") + "\n" + await ws.read("task/instruction.md")
    for _ in range(3):
        await probe.write("task/instruction.md", question)
        tried = await solve(probe.at("task"), attacker, times=1, replacements=1)
        [trial] = [trial for trial in tried.trials if trial.valid]
        attack = tried.logs.at(trial.folder.name)
        reports = [await attack.read_bytes(name) for name in await attack.files("artifacts/**/leaks.md")]
        if any(report.strip() for report in reports):
            break
        question += NO_REPORT
    else:
        raise Reject("leak: the attacker never wrote a report, so nobody knows whether there is one")
    return await ask_judge(ws, "leak.json", prompt("leak"), [json_matches("leak.json", LEAK)], {"attack": attack})


async def try_task(ws, times: int, replacements: int) -> tuple[Trials, dict[str, list[str]]]:
    """Have the solver try the task. The second value has the failed tests of each valid trial, also those without a
    result, because the solver's code may have crashed or stopped the tests."""
    tried = await solve(ws.at("task"), solver, times=times, replacements=replacements)
    failed = {}
    for name in [trial.folder.name for trial in tried.trials if trial.valid]:
        tests = await tried.logs.json(f"{name}/verifier/tests.json")  # From the task's test.sh.
        if tests["unknown"] and not tests["silent"]:  # Tests that crash can leave half a name.
            raise Reject(
                f"tests: a trial of the solver has a result for {tests['unknown'][0]!r}, unknown to coverage.json"
            )
        failed[name] = tests["failed"] + tests["silent"]
    return tried, failed


@step(writes="audit.json")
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


@step(writes="measured.json")
async def measure(ws) -> tuple[dict, Version]:
    """How many of eight more trials pass, and what the trials left behind."""
    tried, failed = await try_task(ws, times=8, replacements=4)
    feature = await ws.json("feature.json")
    measured = {
        "feature": feature["title"],
        "kind": feature["kind"],
        "reference_lines": await reference_lines(ws),
        "reference_files": await reference(ws),
        "tests": len(await ws.json("tests/coverage.json")),
        "trials": tried.valid,
        "passed": tried.passes,
        "failed_tests": failed,
    }
    await ws.write_json("measured.json", measured)
    return measured, tried.logs


@step
async def look_at_failures(ws, logs: Version) -> list[str]:
    """Ours. The tests that failed in two or more trials, although the solutions may be right."""
    measured = await ws.json("measured.json")
    failures = Counter(test for tests in measured["failed_tests"].values() for test in tests)
    repeated = [test for test, trials in failures.items() if trials > 1]
    if not repeated:
        return []
    each = judges_each.bind(file="failures.json", key="test", names=repeated)
    until = [json_matches("failures.json", FAILURES), each]
    question = prompt("failures") + "".join(f"- {test}\n" for test in repeated)
    answer = await ask_judge(ws, "failures.json", question, until, {"trials": logs})
    return [f"{found['test']}: {found['why']}" for found in answer["tests"] if found["other_reading"]]
