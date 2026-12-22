"""Loops and chats: what the core suite does not reach."""

import asyncio

import pytest

from minicomb import LLM, Agent, MinicombError, TransientError, check, step
from tests.support.fakes import FakeSandboxProvider

NUMBER = {"type": "object", "properties": {"size": {"type": "integer"}}, "required": ["size"]}


async def test_closing_a_chat_while_its_sandbox_is_being_created_leaves_none(world, monkeypatch):
    starting = asyncio.Event()
    create = FakeSandboxProvider.create

    async def create_slowly(provider, spec):
        starting.set()
        await asyncio.sleep(0.05)
        return await create(provider, spec)

    @step
    async def pipeline(ws):
        chat = Agent("helper").chat(ws)
        talking = asyncio.create_task(chat.say("Hello."))
        await starting.wait()
        await chat.close()
        await asyncio.wait([talking], timeout=0.2)
        with pytest.raises(MinicombError, match="closed"):
            await chat.say("Are you still there?")
        return world.open_sandboxes

    monkeypatch.setattr(FakeSandboxProvider, "create", create_slowly)
    world.agent("helper", lambda turn: "Hello.")
    item = await world.run_one(pipeline)

    assert item.value == 0, item.reason


async def test_a_turn_that_is_sent_again_starts_from_the_same_files(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Add a line to log.md.")

    def writer(turn):
        turn.write("log.md", turn.read("log.md") + "Rain.\n")
        if len(world.turns("writer")) == 1:
            raise TransientError("the connection was lost")

    world.agent("writer", writer)
    item = await world.run_one(pipeline, {"log.md": "Sun.\n"})

    assert item.files == {"log.md": "Sun.\nRain.\n"}, item.reason


async def test_a_loop_cut_off_during_its_last_checks_keeps_that_turn_and_has_one_more(world):
    broken = True

    @check
    def signed(ws):
        if broken:
            raise RuntimeError("a bug in a helper")
        if "Ada" not in ws.read("letter.md"):
            yield "letter.md is not signed"

    @step
    async def pipeline(ws):
        return (await Agent("writer").work(ws, "Write letter.md.", until=[signed], attempts=1)).attempts

    world.agent("writer", lambda turn: turn.write("letter.md", "Dear Ben, " + turn.read("ending.md")))
    items = {"signed": {"ending.md": "love, Ada"}, "unsigned": {"ending.md": "love"}}
    await world.run(pipeline, items)
    broken = False
    outcomes = await world.run(pipeline, items)

    assert (outcomes["signed"].value, outcomes["unsigned"].status) == (1, "rejected"), outcomes
    assert (len(world.turns("writer")), len(world.sandboxes)) == (3, 3), "only the unsigned letter needed the agent"


async def test_a_loop_is_made_again_when_a_folder_it_reads_has_changed(world, tmp_path):
    guide = tmp_path / "guide"
    guide.mkdir()

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Follow the guide.", reading={"guide": guide})
        raise RuntimeError("a bug, so that the item runs every time")

    world.agent("writer", lambda turn: None)
    for rule in ("Be brief.", "Be brief.", "Be bold."):
        (guide / "style.md").write_text(rule)
        await world.run_one(pipeline)

    assert len(world.turns("writer")) == 2


async def test_a_stopped_turn_in_a_chat_goes_back_and_keeps_its_edits(world):
    @step
    async def pipeline(ws):
        return [await Agent("helper").chat(ws).say("Measure it.", schema=NUMBER), ws.read("notes.md")]

    async def helper(turn):
        if turn.number == 1:
            turn.write("notes.md", "9 metres")
            await asyncio.Event().wait()
        return {"size": int(turn.read("notes.md").split()[0])}

    world.agent("helper", helper, turn_timeout_s=0.1)
    item = await world.run_one(pipeline)

    assert item.value == [{"size": 9}, "9 metres"], item.reason


@pytest.mark.parametrize("reply", ['```json\n{"size": 9}\n```', 'I measured it twice.\n\n```\n{"size": 9}\n```\nDone.'])
async def test_json_in_a_code_block_is_accepted(world, reply):
    @step
    async def pipeline(ws):
        return await LLM("editor").ask("How long is it?", schema=NUMBER)

    world.llm("editor", [reply])

    assert (await world.run_one(pipeline)).value == {"size": 9}
