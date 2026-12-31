"""Does the task grade right? The real program has to pass every test twice, and three empty shells have to fail."""

import hashlib
import json
import shutil
import xml.etree.ElementTree as ET
from asyncio import gather
from pathlib import Path

from task import RUNTIME, as_root

from minicomb import Workspace, check
from minicomb.harbor import solve

REFERENCE = "reference"
CONTROLS = {"empty": "exit 0", "empty-error": "exit 1", "delegate": 'exec /reference/program "$@"'}
"""Programs that solve nothing. `delegate` works only if the tests' machine has the real program, which it must not."""


@check(writes=["evidence/", "evidence.json"])
async def qualified(ws: Workspace) -> list[str]:
    hashes = await ws.hashes("seed.json", "task/", "reference/")
    revision = hashlib.sha256(json.dumps(hashes).encode()).hexdigest()
    task = await ws.fetch("task/") / "task"
    variants = [variant(task, case) for case in (REFERENCE, *CONTROLS)]
    # A trial without a reward fails the item, and only a control gets one more chance first: a real program that gives a
    # result only at the second try may work only sometimes.
    tried = await gather(
        solve(variants[0], None, times=2),
        *(solve(control, None, times=1, replacements=1) for control in variants[1:]),
    )

    rows, problems = [], []
    for case, trials in zip((REFERENCE, *CONTROLS), tried, strict=True):
        kept = await trials.logs.fetch("!*/artifacts/")  # Those are copies of the program.
        for number, trial in enumerate((trial for trial in trials.trials if trial.valid), 1):
            name = f"{case}-{number}" if case == REFERENCE else case
            folder, logs = kept / trial.folder.name, f"evidence/{revision[:12]}/{name}"
            await ws.copy(folder, logs)
            report = folder / "verifier/results.xml"
            tests = case_results(report.read_bytes()) if report.exists() else []
            rows.append({"case": name, "reward": trial.reward, "tests": tests})
            if problem := misjudged(name, trial.reward, tests):
                problems.append(f"{name}: {problem}.\n{_shown(folder, logs)}")
    await ws.write_json("evidence.json", {"input_digest": revision, "passed": not problems, "rows": rows})
    return problems


def variant(task: Path, case: str) -> Path:
    """A copy of the task beside it, with this program as its solution."""
    folder = shutil.copytree(task, task.with_name(case), symlinks=True)
    config, script = folder / "task.toml", folder / "tests/test.sh"
    config.write_text(as_root(config.read_text()))
    if case in CONTROLS:
        shutil.rmtree(folder / "solution/reference")
        (folder / "solution/solve.sh").write_text(control_solution(CONTROLS[case]))
        shutil.copy(RUNTIME / "task/fail_fast.py", folder / "tests/control-fail-fast.py")
        script.write_text(script.read_text().replace("/tests/verify.py", "/tests/control-fail-fast.py"))
    return folder


def control_solution(program: str) -> str:
    return (
        "#!/bin/bash\nset -eu\nmkdir -p /app\n"
        "cat > /app/build.sh <<'BUILD'\n#!/bin/sh\nexit 0\nBUILD\n"
        f"cat > /app/program <<'PROGRAM'\n#!/bin/sh\n{program}\nPROGRAM\n"
        "chmod 755 /app /app/build.sh /app/program\n"
    )


def misjudged(case: str, reward: float | None, tests: list[dict]) -> str | None:
    """Why a trial speaks against the task. The real program needs the full reward from a suite without any failed or
    skipped test, and a control has to get less than that."""
    if not case.startswith(REFERENCE):
        return None if reward is not None and 0 <= reward < 1 else f"expected a reward in [0, 1), got {reward}"
    if reward != 1:
        return f"expected reward 1, got {reward}"
    if not tests or any(test["status"] != "passed" for test in tests):
        return "native qualification needs a nonempty suite with no failures, errors or skipped cases"
    return None


def case_results(report: bytes) -> list[dict]:
    return [
        {
            "name": "::".join(filter(None, (case.get("classname"), case.get("name")))),
            "status": next((s for s in ("error", "failure", "skipped") if case.find(s) is not None), "passed"),
        }
        for case in ET.fromstring(report).iter("testcase")
    ]


def _shown(folder: Path, logs: str) -> str:
    """What went wrong in the tests, for the agent that has to repair them, which finds `folder` at `logs`."""
    report, printed = folder / "verifier/results.xml", folder / "verifier/test-stdout.txt"
    if details := _failures(report.read_bytes()) if report.exists() else []:
        path, text = report, "\n".join(details[:3])[-2400:]
    elif printed.exists():
        path, text = printed, printed.read_text(errors="replace")[-2400:]
    else:
        path, text = printed, "No verifier stdout retained."
    return f"--- {logs}/{path.relative_to(folder)} (bounded excerpt) ---\n{text}"


def _failures(report: bytes) -> list[str]:
    found = []
    for case in ET.fromstring(report).iter("testcase"):
        issues = [issue for tag in ("failure", "error", "skipped") if (issue := case.find(tag)) is not None]
        if issues:
            found.append(f"{case.get('name')}: {issues[0].get('message', '')}\n{(issues[0].text or '')[-1000:]}")
    return found
