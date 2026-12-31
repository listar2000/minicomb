"""The versions of an item's files: which there are, what made each, and getting one back."""

import asyncio
import os

import pytest

from minicomb import Agent, MinicombError, Reject, check, step
from minicomb.engine.export import export
from minicomb.engine.record import open_record
from tests.support.world import read_files


async def test_each_version_says_what_made_it_and_what_it_changed(world):
    @check(writes="report.md")
    def is_whole(ws):
        ws.write("scratch.md", "Only for this check.")
        ws.write("report.md", "Read.")
        if "end" not in ws.read("draft.md"):
            yield "draft.md has no end"

    @step
    async def pipeline(ws):
        await ws.write("brief.md", "Brief.")
        await ws.write("notes.md", "Notes.")
        await Agent("writer").work(ws, "Write draft.md.", until=[is_whole])
        await ws.run("mv notes.md old.md", writes=None)
        await ws.write("index.md", "Index.")

    world.agent("writer", lambda reply: reply.write("draft.md", "A start" if reply.number == 1 else "The end"))
    item = await world.run_one(pipeline, {"topic.md": "Weather"})
    versions = open_record(world.out).versions("item")

    assert item.status == "done", item.reason
    assert [(one.by, one.agent, *named(one)) for one in versions] == [
        ("input", "", "+topic.md"),
        ("code", "", "+brief.md", "+notes.md"),
        ("reply", "writer", "+draft.md"),
        ("check", "", "+report.md"),
        ("reply", "writer", "draft.md"),
        ("command", "", "+old.md", "-notes.md"),
        ("code", "", "+index.md"),
    ]
    assert [one.part and one.part.attempt for one in versions] == [None, None, 1, 1, 2, None, None]
    assert [one.parent for one in versions] == [None, *(one.id for one in versions[:-1])], "each follows the last"


async def test_calls_side_by_side_are_lines_that_land(world):
    @step(writes="page.md")
    async def draft(ws):
        await ws.write("scratch.md", "Ends with the step.")
        await Agent("writer").work(ws, "Write page.md.", writes="page.md")

    @step
    async def pipeline(ws):
        await asyncio.gather(
            Agent("reader").work(ws, "Write notes.md.", writes="notes.md"),
            Agent("painter").work(ws, "Write photo.svg.", writes="photo.svg"),
        )
        await draft(ws)
        raise Reject("nobody would read it")

    for name, file in (("reader", "notes.md"), ("painter", "photo.svg"), ("writer", "page.md")):
        world.agent(name, lambda reply, file=file: reply.write(file, "Something"))
    await world.run_one(pipeline)
    first, *others = open_record(world.out).versions("item")
    beside = sorted(others[:2], key=lambda one: one.agent)
    landing, code, writing, landed = others[2:]

    assert [(one.by, one.agent, one.parent, named(one)) for one in beside] == [
        ("reply", "painter", first.id, ["+photo.svg"]),
        ("reply", "reader", first.id, ["+notes.md"]),
    ]
    assert landing.by == "landing"
    assert {landing.parent, landing.lands} == {one.id for one in beside}, "one landed on top of the other"
    assert (code.by, code.parent, named(code)) == ("code", landing.id, ["+scratch.md"])
    assert (writing.agent, writing.parent) == ("writer", code.id)
    assert (landed.by, landed.step, landed.parent, landed.lands) == (
        "landing",
        "pipeline/draft",
        landing.id,
        writing.id,
    )
    assert named(landed) == ["+page.md"]


async def test_a_run_that_goes_on_names_what_it_makes_anew(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write draft.md.")
        await Agent("critic").work(ws, "Write review.md.")

    world.agent("writer", lambda reply: reply.write("draft.md", "Draft."))
    world.agent("critic", lambda reply: reply.write("review.md", "Good."))
    await world.interrupt(pipeline, {"item": {}}, agent="critic")
    await world.run_one(pipeline)
    versions = open_record(world.out).versions("item")

    assert [(one.run, one.by, one.agent) for one in versions] == [
        (1, "input", ""),
        (1, "reply", "writer"),
        (2, "reply", "critic"),
    ]
    assert versions[2].parent == versions[1].id


async def test_the_files_of_every_version_can_be_brought_back_when_the_run_is_over(world, tmp_path):
    @check
    def has_an_end(ws):
        if "end" not in ws.read("draft.md"):
            yield "draft.md has no end"

    @step
    async def pipeline(ws):
        await ws.run("echo 'echo hi' > run.sh; chmod +x run.sh; ln -s topic.md link", writes=None)
        await Agent("writer").work(ws, "Write draft.md.", until=[has_an_end])

    world.limits["attempts"] = 2
    world.agent("writer", lambda reply: reply.write("draft.md", f"Start {reply.number}"))
    item = await world.run_one(pipeline, {"topic.md": "Weather"})
    record = open_record(world.out)
    first, command, *attempts = record.versions("item")

    assert item.status == "rejected"
    assert world.open_sandboxes == 0
    *_, last = record.item("item").kept.calls.values()
    assert last.replies[-1].commit == attempts[-1].id, "a finished call says which version it left"
    for number, version in enumerate([first, command, *attempts]):
        assert (await export(record, tmp_path / str(number), "item", version.id[:8])).left == []
    assert world.open_sandboxes == 0, "one that is started for this is stopped"

    before = {"topic.md": "Weather"}
    after = {**before, "link": "Weather", "run.sh": "echo hi\n"}
    assert [read_files(tmp_path / str(number) / "item") for number in range(4)] == [
        before,
        after,
        {**after, "draft.md": "Start 1"},
        {**after, "draft.md": "Start 2"},
    ]
    assert os.readlink(tmp_path / "1/item/link") == "topic.md"
    assert os.access(tmp_path / "1/item/run.sh", os.X_OK)
    assert not os.access(tmp_path / "1/item/topic.md", os.X_OK)

    with pytest.raises(MinicombError, match="0/item is there already"):
        await export(record, tmp_path / "0", "item", first.id)
    with pytest.raises(MinicombError, match='no version "nothing"'):
        await export(record, tmp_path / "new", "item", "nothing")
    with pytest.raises(MinicombError, match='no item "nobody"'):
        await export(record, tmp_path / "new", "nobody", first.id)
    assert not (tmp_path / "new").exists()


def named(version):
    """The names of what changed, with a sign for what was added or deleted."""
    kinds = {kind: version.files[kind]["first"] for kind in ("changed", "added", "deleted")}
    signs = {**dict.fromkeys(kinds["added"], "+"), **dict.fromkeys(kinds["deleted"], "-")}
    return sorted(signs.get(name, "") + name for name in kinds["changed"])
