"""What the checks of the example `cloud-task-sourcing` refuse."""

import sys

import pytest

QUOTE = "It does not guarantee that only one client is acting as a leader."


@pytest.mark.parametrize(
    ("source", "quote", "uses", "told"),
    [
        ("sources/a.md", QUOTE, "s3", ""),
        ("sources/b.md", QUOTE, "s3", "names sources/b.md, which is not a file"),
        ("sources/a.md", "one client", "s3", "at least 20 characters"),
        ("sources/a.md", QUOTE.replace("not ", ""), "s3", "which is not in sources/a.md"),
        ("sources/a.md", QUOTE, "ec2", "'ec2', which is not in emulator.json"),
        ("sources/a.md", QUOTE, "iam", "nothing is refused"),
    ],
)
async def test_an_idea_needs_true_quotes_and_what_the_emulator_can_do(
    problems, load_example, source, quote, uses, told
):
    load_example("cloud-task-sourcing")
    checks = sys.modules["checks"]
    files = {
        "sources/a.md": "https://example.com/leader\n" + QUOTE.replace(" ", "\n"),
        "idea.json": {"story": [{"source": source, "quote": quote}], "task": {"uses": [uses]}},
        "emulator.json": {"features": {"s3": {"works": True}, "iam": {"works": False, "note": "nothing is refused"}}},
    }

    found = await problems(files, checks.each_quote_is_in_its_source, checks.only_uses_what_works)

    assert told in found and bool(told) == bool(found)
