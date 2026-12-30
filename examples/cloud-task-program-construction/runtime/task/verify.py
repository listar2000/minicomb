"""Own the verifier's children and publish a reward only after they are reaped."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

# -I excludes the script directory; only this root-owned directory may supply helpers.
sys.path.insert(0, str(Path(__file__).parent))
from build import isolate_children, reap_children
from build import main as build_candidate
from harness import give_to_candidate, outcomes, score
from runtime_adapter import VENUE_COMMAND


def reclaim(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchown(descriptor, 0, 0)
        os.fchmod(descriptor, 0o755)
    finally:
        os.close(descriptor)


def ctrf(cases, start, stop):
    tests = [
        {
            "name": "::".join(filter(None, case)),
            "status": "skipped" if tags == {"skipped"} else "failed" if tags else "passed",
        }
        for case, tags in cases.items()
    ]
    counts = {status: sum(test["status"] == status for test in tests) for status in ("passed", "failed", "skipped")}
    summary = {"tests": len(tests), **counts, "pending": 0, "other": 0, "start": start, "stop": stop}
    return {"results": {"tool": {"name": "pytest"}, "summary": summary, "tests": tests}}


def main(tests=("/tests",), *, plugins=()):
    logs = Path("/logs/verifier")
    logs.mkdir(parents=True, exist_ok=True)
    logs.chmod(0o700)
    Path("/tests").chmod(0o700)
    for name in ("reward.txt", "reward.json", "reward.tmp", "results.xml", "ctrf.json", "ctrf.tmp"):
        (logs / name).unlink(missing_ok=True)
    if VENUE_COMMAND:
        # Before this process becomes the subreaper, so the venue's endpoint watcher outlives candidate cleanup.
        # A venue that never comes up is an infrastructure failure: no reward is published.
        subprocess.run(VENUE_COMMAND, stdin=subprocess.DEVNULL, timeout=600, check=True)
    isolate_children()
    reclaim("/app")
    give_to_candidate("/app", recursive=True)
    try:
        start = int(time.time() * 1000)
        built = build_candidate()
        if not built:
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-p",
                    "pytest_timeout",
                    "--timeout=60",
                    "-q",
                    "-s",
                    "--junitxml=/logs/verifier/results.xml",
                    *[arg for plugin in plugins for arg in ("-p", plugin)],
                    *tests,
                ],
                cwd="/tests",
                timeout=3600,
                check=False,
            )
    finally:
        reap_children()
    reward, cases = 0.0, {(None, "build"): {"failure"}}
    if not built:
        cases = outcomes(logs / "results.xml")
        reward = score(result.returncode, cases)
    (logs / "ctrf.tmp").write_text(json.dumps(ctrf(cases, start, int(time.time() * 1000))))
    (logs / "ctrf.tmp").replace(logs / "ctrf.json")
    (logs / "reward.tmp").write_text(f"{reward}\n")
    (logs / "reward.tmp").replace(logs / "reward.txt")


if __name__ == "__main__":
    main()
