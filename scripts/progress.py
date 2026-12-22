"""Report the project's progress: how much of the core suite passes.

    uv run python scripts/progress.py
    uv run python scripts/progress.py --against origin/main

`--against` also runs the suite as it was where this branch left that Git ref, and exits with 1 if a test that passed
there does not pass here. What was merged into the ref since then does not count.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CORE = "tests/core"


@dataclass
class Results:
    tests: dict[str, str] = field(default_factory=dict)
    """What happened to each test, by its pytest ID. Only `passed` counts as passing."""
    uncollected: dict[str, str] = field(default_factory=dict)
    """The files, or classes in them, whose tests pytest could not list, and why."""

    @property
    def broken_files(self) -> set[str]:
        return {part.split("::")[0] for part in self.uncollected}


# Pytest loads this file as a plugin in its own process and calls these hooks.

recorded = Results()


def pytest_collectreport(report: pytest.CollectReport) -> None:
    if not report.passed:
        recorded.uncollected[report.nodeid] = report.longreprtext


def pytest_collection_finish(session: pytest.Session) -> None:
    recorded.tests.update({item.nodeid: "not run" for item in session.items})


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if report.when == "call" or not report.passed:
        recorded.tests[report.nodeid] = report.outcome


def pytest_sessionfinish() -> None:
    Path(os.environ["PROGRESS_FILE"]).write_text(json.dumps([recorded.tests, recorded.uncollected]))


def run_suite(tree: Path) -> Results:
    """Run the core suite of the checkout at `tree`, with that checkout's code and dependencies."""
    if not (tree / CORE).is_dir():
        return Results()
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder, "results.json")
        process = subprocess.run(
            ["uv", "run", "--frozen", "pytest", CORE, "-p", "progress", "-q", "--continue-on-collection-errors"],
            cwd=tree,
            env={**os.environ, "PYTHONPATH": str(ROOT / "scripts"), "PROGRESS_FILE": str(file)},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        # Partial results would hide tests, so anything but a finished session is an error, here and at the ref.
        finished = {pytest.ExitCode.OK, pytest.ExitCode.TESTS_FAILED, pytest.ExitCode.NO_TESTS_COLLECTED}
        if process.returncode not in finished or not file.exists():
            sys.exit(f"{process.stdout}\nThe core suite in {tree} did not run to its end. See the output above.")
        results = Results(*json.loads(file.read_text()))
    known = {function_of(test) for test in results.tests}
    for file_name in results.broken_files:
        for name in tests_in_source(tree / file_name):
            if f"{file_name}::{name}" not in known:
                results.tests[f"{file_name}::{name}"] = "not collected"
    return results


def function_of(test: str) -> str:
    """`file::Class::test_name[parameters]` as `file::test_name`."""
    file, *_, name = test.split("[")[0].split("::")
    return f"{file}::{name}"


def tests_in_source(file: Path) -> list[str]:
    """The tests of a file that pytest cannot collect. It may not even parse, so this only looks for their names."""
    return re.findall(r"^\s*(?:async )?def (test_\w+)", file.read_text(errors="replace"), re.MULTILINE)


def git(*arguments: str) -> str:
    process = subprocess.run(["git", *arguments], cwd=ROOT, stdout=subprocess.PIPE, text=True)
    if process.returncode:
        sys.exit(f"`git {' '.join(arguments)}` failed, so there is nothing to compare with.")
    return process.stdout.strip()


def run_suite_at(commit: str) -> Results:
    with tempfile.TemporaryDirectory() as folder:
        tree = Path(folder, "tree")
        git("worktree", "add", "--quiet", "--detach", str(tree), commit)
        try:
            return run_suite(tree)
        finally:
            git("worktree", "remove", "--force", str(tree))


def lost_tests(before: Results, now: Results) -> dict[str, str]:
    """What happened to each test that passed before and does not now."""
    lost = {}
    for test, outcome in before.tests.items():
        if outcome == "passed" and now.tests.get(test) != "passed":
            absent = "not collected" if test.split("::")[0] in now.broken_files else "missing"
            lost[test] = now.tests.get(test, absent)
    return lost


def share(outcomes: Collection[str]) -> tuple[str, str]:
    passed = sum(outcome == "passed" for outcome in outcomes)
    return f"{passed} of {len(outcomes)}", f"{passed / max(len(outcomes), 1):.1%}"


def report(now: Results, *, markdown: bool) -> str:
    files = defaultdict[str, list[str]](list)
    for test, outcome in now.tests.items():
        files[test.split("::")[0]].append(outcome)
    rows = [(file, *share(outcomes)) for file, outcomes in sorted(files.items())]
    rows.append(("All", *share(now.tests.values())))
    if markdown:
        lines = ["## Core suite", "", "| File | Passing | |", "| --- | --: | --: |"]
        lines += [f"| {' | '.join(row)} |" for row in rows]
    else:
        width = max(len(file) for file, *_ in rows)
        lines = [f"{file:<{width}} {passing:>12} {percentage:>7}" for file, passing, percentage in rows]
    for part, reason in now.uncollected.items():
        lines += ["", f"COULD NOT COLLECT {part}. Its tests count as not passing.", "", "```", reason, "```"]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Report how much of the core suite passes.")
    parser.add_argument(
        "--against", metavar="REF", help="fail if a test that passed where this branch left REF does not pass here"
    )
    parser.add_argument(
        "--approved", action="store_true", help="do not fail for tests in files that the branch changed; list them"
    )
    parser.add_argument("--markdown", action="store_true", help="print the report for a GitHub job summary")
    options = parser.parse_args()

    now = run_suite(ROOT)
    print(report(now, markdown=options.markdown))
    if not options.against:
        return 0

    base = git("merge-base", options.against, "HEAD")
    before = run_suite_at(base)
    passing, percentage = share(before.tests.values())
    print(f"\nBefore, at {base[:9]}: {passing} core tests passed ({percentage}).")

    lost = lost_tests(before, now)
    changed = git("diff", "--name-only", "--no-renames", base, "--", CORE).splitlines() if options.approved else []
    allowed = {test for test in lost if test.split("::")[0] in changed}
    for title, tests in [
        ("APPROVED: these core tests passed before and do not now, in files whose change was approved", allowed),
        ("BROKEN: these core tests passed before and do not now", lost.keys() - allowed),
    ]:
        if tests:
            print(f"\n{title}:\n")
            print("\n".join(f"- {test}: {lost[test]}" for test in sorted(tests)))
    return 1 if lost.keys() - allowed else 0


if __name__ == "__main__":
    sys.exit(main())
