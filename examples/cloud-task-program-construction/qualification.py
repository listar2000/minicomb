"""Does the task grade right? The real program has to pass every test twice, and three empty shells have to fail."""

import hashlib
import json
import xml.etree.ElementTree as ET
from asyncio import gather

from task import RUNTIME, as_root

from minicomb import Workspace, check
from minicomb.harbor import solve

REFERENCE = "reference"
CONTROLS = {"empty": "exit 0", "empty-error": "exit 1", "delegate": 'exec /reference/program "$@"'}
"""Programs that solve nothing. `delegate` works only if the tests' machine has the real program, which it must not."""


@check(keeps=["evidence/", "evidence.json"])
async def qualified(ws: Workspace) -> list[str]:
    revision = hashlib.sha256(json.dumps(ws.hashes("seed.json", "task/", "reference/")).encode()).hexdigest()
    for case in (REFERENCE, *CONTROLS):
        write_variant(ws, case)
    # A trial without a reward fails the item, and only a control gets one more chance first: a real program that gives a
    # result only at the second try may work only sometimes.
    tried = await gather(
        solve(ws.at(f"variants/{REFERENCE}"), None, times=2),
        *(solve(ws.at(f"variants/{case}"), None, times=1, replacements=1) for case in CONTROLS),
    )

    rows, problems = [], []
    for case, trials in zip((REFERENCE, *CONTROLS), tried, strict=True):
        for number, trial in enumerate((trial for trial in trials.trials if trial.valid), 1):
            name = f"{case}-{number}" if case == REFERENCE else case
            logs = f"evidence/{revision[:12]}/{name}"
            ws.copy(trial.folder, logs)
            ws.remove(f"{logs}/artifacts/")  # Copies of the program.
            report = f"{logs}/verifier/results.xml"
            tests = case_results(ws.read_bytes(report)) if ws.exists(report) else []
            rows.append({"case": name, "reward": trial.reward, "tests": tests})
            if problem := misjudged(name, trial.reward, tests):
                problems.append(f"{name}: {problem}.\n{_shown(ws, logs)}")
    ws.write_json("evidence.json", {"input_digest": revision, "passed": not problems, "rows": rows})
    return problems


def write_variant(ws: Workspace, case: str) -> None:
    ws.copy("task", f"variants/{case}")
    variant = ws.at(f"variants/{case}")
    variant.write("task.toml", as_root(variant.read("task.toml")))
    if case == REFERENCE:
        return
    variant.remove("solution/")
    variant.write("solution/solve.sh", control_solution(CONTROLS[case]))
    variant.copy(RUNTIME / "task/fail_fast.py", "tests/control-fail-fast.py")
    variant.write(
        "tests/test.sh", variant.read("tests/test.sh").replace("/tests/verify.py", "/tests/control-fail-fast.py")
    )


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


def _shown(ws: Workspace, logs: str) -> str:
    """What went wrong in the tests, for the agent that has to repair them."""
    report, printed = f"{logs}/verifier/results.xml", f"{logs}/verifier/test-stdout.txt"
    details = _failures(ws.read_bytes(report)) if ws.exists(report) else []
    if details:
        path, text = report, "\n".join(details[:3])[-2400:]
    elif ws.exists(printed):
        path, text = printed, ws.read_bytes(printed).decode(errors="replace")[-2400:]
    else:
        path, text = printed, "No verifier stdout retained."
    return f"--- {path} (bounded excerpt) ---\n{text}"


def _failures(report: bytes) -> list[str]:
    found = []
    for case in ET.fromstring(report).iter("testcase"):
        issues = [issue for tag in ("failure", "error", "skipped") if (issue := case.find(tag)) is not None]
        if issues:
            found.append(f"{case.get('name')}: {issues[0].get('message', '')}\n{(issues[0].text or '')[-1000:]}")
    return found
