"""The table of an item's versions."""

import dataclasses
from collections.abc import Collection

from minicomb.cli.version_page import version_lines
from minicomb.engine.events import Event
from minicomb.engine.parts import Parts
from minicomb.engine.trees import committed


def commit(id: str, parent: str | None, **names: Collection[str]) -> dict:
    """The data of an event with the names that were `changed`, and which of them were `added` or `deleted`."""
    return dataclasses.asdict(committed(id * 32, names, parent=parent and parent * 32))


def test_it_says_what_made_each_version_and_what_became_of_the_files():
    first = commit("1", None, changed=["notes.md", "old.md"], added=["notes.md", "old.md"])
    wrote = commit("2", "1", changed=["page.md", "notes.md"], added=["page.md"])
    events = [
        Event("item_started", 0, "a"),
        Event("committed", 0, "a", data=first),
        Event("attempt_started", 1, "a", "pipe", {"attempt": 1, "attempts": 3, "agent": "writer"}, "writer.work"),
        Event("reply_started", 1, "a", "pipe", {"agent": "writer", "model": ""}, "writer.work", 1),
        Event("committed", 1, "a", "pipe", wrote, "writer.work", 1),
        Event("committed", 2, "a", "pipe", commit("3", "1", changed=["old.md"], deleted=["old.md"])),
    ]
    assert [line.plain.rstrip() for line in version_lines(Parts("a", events).versions, 100)] == [
        "  version   follows   made by        files",
        "  1111111             the input      + notes.md, old.md",
        "  2222222             writer 1/3     + page.md  ~ notes.md",
        "  3333333   1111111   its own code   - old.md",
    ]
