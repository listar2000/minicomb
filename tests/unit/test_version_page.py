"""The table of an item's versions."""

import dataclasses
from collections.abc import Collection

from minicomb.cli.version_page import files_in_short, version_lines
from minicomb.engine.events import Event
from minicomb.engine.parts import Parts
from minicomb.engine.trees import committed


def commit(id: str, parent: str | None, **names: Collection[str]) -> dict:
    """The data of an event with the names that were `changed`, and which of them were `added` or `deleted`."""
    return dataclasses.asdict(committed(id, names, parent=parent))


def test_it_shows_only_the_columns_that_say_something_and_ids_that_can_be_told_apart():
    def drawn(*commits: dict) -> list[str]:
        events = [Event("item_started", 0, "a"), Event("committed", 0, "a", data=commits[0])]
        events += [Event("committed", 0, "a", "pipe", commit) for commit in commits[1:]]
        return [line.plain.rstrip() for line in version_lines(Parts("a", events).versions, 100)]

    first, second = "1234567a" + "0" * 24, "1234567b" + "0" * 24
    begun = commit(first, None, changed=["notes.md"], added=["notes.md"])
    assert drawn(begun, commit(second, first, changed=["page.md", "notes.md"], added=["page.md"])) == [
        "  version    made by        files",
        "  1234567a   the input      + notes.md",
        "  1234567b   its own code   + page.md  ~ notes.md",
    ]
    beside = commit("2" * 32, first, changed=["notes.md"], deleted=["notes.md"])
    assert (
        drawn(begun, commit(second, first, changed=[]), beside)[-1]
        == "  22222222   1234567a   its own code   - notes.md"
    )


def test_it_says_which_loop_of_an_agent_made_a_version():
    first, turn, lands = (digit * 32 for digit in "123")
    loop = {"attempt": 1, "attempts": 3, "agent": "writer"}
    events = [
        Event("item_started", 0, "a"),
        Event("committed", 0, "a", data=commit(first, None, changed=[])),
        Event("attempt_started", 1, "a", "pipe", loop, call="writer.work#2"),
        Event("turn_started", 1, "a", "pipe", {"agent": "writer", "model": ""}, call="writer.work#2", turn=1),
        Event("committed", 2, "a", "pipe", commit(turn, first, changed=["b.md"]), call="writer.work#2", turn=1),
        Event("committed", 3, "a", "pipe", commit(lands, turn, changed=["b.md"]) | {"lands": turn}, call="verify#3"),
    ]
    lines = [line.plain for line in version_lines(Parts("a", events).versions, 100)[2:]]
    assert ["writer#2 1/3" in lines[0], "verify#3 lands" in lines[1]] == [True, True], lines


def test_of_very_many_files_it_names_the_first_and_counts_the_others():
    pages = [f"{n:05}.md" for n in range(50_000)]
    told = commit("1", None, changed=[*pages, "zoo.md"], added=pages)
    assert files_in_short(told).plain == "+ 00000.md, 00001.md, 00002.md, 00003.md and 49996 more  ~ 1 file"
