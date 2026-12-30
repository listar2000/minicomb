#!/usr/bin/env python3
"""Hold a pull request to docs/dev/testing.md: `BODY="$(cat description.md)" scripts/check_tests.py origin/main`."""

import os
import re
import subprocess
import sys
from pathlib import Path

SCRIPTED = re.compile(r"\bworld\.(agent|llm|trials)\(")
RUNS_AGENTS = (
    "examples/*/*.py",
    "examples/*/prompts/",
    "examples/*/minicomb.toml",
    "src/minicomb/pipeline/agent.py",
    "src/minicomb/pipeline/harness.py",
    "src/minicomb/plugins/harnesses/",
)


def git(*command: str) -> str:
    return subprocess.run(["git", *command], check=True, capture_output=True, text=True).stdout


def tests_in(commit: str) -> set[str]:
    found = subprocess.run(
        ["git", "grep", "-hoE", r"^ *(async )?def test_\w+", commit, "--", "tests"], capture_output=True, text=True
    )
    return set(re.findall(r"test_\w+", found.stdout))


def growth(base: str, *paths: str) -> int:
    counts = [line.split("\t") for line in git("diff", "--numstat", base, "HEAD", "--", *paths).splitlines()]
    return sum(int(added) - int(gone) for added, gone, _ in counts if added != "-")


def main(base: str, body: str) -> int:
    problems = []
    for file in sorted(Path("tests").rglob("test_*.py")):
        text = file.read_text()
        if "load_example" in text and SCRIPTED.search(text):
            problems.append(f"{file} scripts a model or trials for an example. Call the example's checks directly.")

    before, after = tests_in(base), tests_in("HEAD")
    new, gone = sorted(after - before), before - after
    if len(new) > len(gone) and (missing := [name for name in new if not re.search(rf"\b{name}\b", body)]):
        problems.append("Name these new tests in the description, each with what would break without it:")
        problems += [f"  {name}" for name in missing]
    tests, code = growth(base, "tests"), growth(base, "src", "examples")
    if tests > max(100, code) and not re.search(r"^Tests grew: *\S", body, re.MULTILINE):
        problems.append("The tests grew much more than the code. Say why in a line that begins with `Tests grew:`.")
    changed = git(
        "diff", "--name-only", base, "HEAD", "--", *(f":(glob){p}{'**' * p.endswith('/')}" for p in RUNS_AGENTS)
    )
    if changed and not re.search(r"^Real run: *\S", body, re.MULTILINE):
        problems.append(
            "What runs agents changed. Say in a line that begins with `Real run:` which item ran and how it"
        )
        problems.append(f"ended, or why none was needed. Changed: {', '.join(changed.split())}")

    print(f"Tests: {len(new)} added, {len(gone)} removed; lines: {tests:+} tests, {code:+} code")
    print("\n".join(problems))
    return bool(problems)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], os.environ.get("BODY", "")))
