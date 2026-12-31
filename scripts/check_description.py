#!/usr/bin/env python3
"""Hold a pull request to contributing/testing.md, and its docs to contributing/writing.md:
`BODY="$(cat description.md)" scripts/check_description.py origin/main`."""

import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

SCRIPTED = re.compile(r"\bworld\.(agent|llm|trials)\(")
RUNS_AGENTS = (
    "examples/*/**",
    "src/minicomb/pipeline/agent.py",
    "src/minicomb/pipeline/harness.py",
    "src/minicomb/plugins/harnesses/**",
)
EXAMPLE_DOCS = ("examples/*/README.md", "examples/*/NOTES.md", "examples/*/flow.svg")
DOCS = ("*.md", "docs/**/*.md", "contributing/**/*.md", "examples/*.md", "examples/**/README.md", "examples/*/NOTES.md")
MADE = "docs/api/**"


def git(*command: str) -> str:
    return subprocess.run(["git", *command], check=True, capture_output=True, text=True).stdout


def tests_in(commit: str) -> Counter[str]:
    found = subprocess.run(
        ["git", "grep", "-hoE", r"^ *(async )?def test_\w+", commit, "--", "tests"], capture_output=True, text=True
    )
    return Counter(re.findall(r"test_\w+", found.stdout))  # Two files may each have one of the same name.


def growth(base: str, *paths: str) -> int:
    counts = [line.split("\t") for line in git("diff", "--numstat", base, "HEAD", "--", *paths).splitlines()]
    return sum(int(added) - int(gone) for added, gone, _ in counts if added != "-")


def words(commit: str) -> int:
    """How many words the docs have. The API reference has those of the docstrings."""
    paths = [f":(glob){path}" for path in DOCS] + [f":(exclude,glob){MADE}"]
    return len(git("grep", "-hoE", "[^[:space:]]+", commit, "--", *paths).splitlines())


def main(base: str, body: str) -> int:
    body = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)  # The template explains these lines in a comment.
    problems = []
    for file in sorted(Path("tests").rglob("*.py")):
        text = file.read_text()
        if "load_example" in text and SCRIPTED.search(text):
            problems.append(f"{file} scripts a model or trials for an example. Call the example's checks directly.")

    before, after = tests_in(base), tests_in("HEAD")
    new, gone = after - before, before - after
    missing = [name for name in sorted(new) if not re.search(rf"\b{name}\b", body)]
    if missing and new.total() > gone.total():
        problems.append("Name these new tests in the description, each with what would break without it:")
        problems += [f"  {name}" for name in missing]
    tests, code = growth(base, "tests"), growth(base, "src", "examples")
    if tests > max(100, code) and not re.search(r"^Tests grew: *\S", body, re.MULTILINE):
        problems.append("The tests grew much more than the code. Say why in a line that begins with `Tests grew:`.")
    paths = [f":(glob){path}" for path in RUNS_AGENTS] + [f":(exclude,glob){path}" for path in EXAMPLE_DOCS]
    changed = git("diff", "--name-only", base, "HEAD", "--", *paths)
    if changed and not re.search(r"^Real run: *\S", body, re.MULTILINE):
        problems.append(
            "What runs agents changed. Say in a line that begins with `Real run:` which item ran and how it"
        )
        problems.append(f"ended, or why none was needed. Changed: {', '.join(changed.split())}")

    longer = words("HEAD") - words(base)
    if longer > 0 and not re.search(r"^Docs grew: *[^\s<]", body, re.MULTILINE):
        problems.append(f"The docs have {longer} more words. Correct or cut what is there, or say in a line that")
        problems.append("begins with `Docs grew:` which feature or fact needs them. See contributing/writing.md.")

    print(f"Tests: {new.total()} added, {gone.total()} removed; lines: {tests:+} tests, {code:+} code")
    print(f"Words of the docs: {longer:+}")
    print("\n".join(problems))
    return bool(problems)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], os.environ.get("BODY", "")))
