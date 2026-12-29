"""Loops and chats: what the core suite does not reach."""

import asyncio
import re
import shutil
import time
from contextlib import suppress

import pytest

from minicomb import LLM, Agent, MinicombError, TransientError, Workspace, check, step, verify
from minicomb.engine.record import open_record
from minicomb.protocols import TurnEvent, Usage
from tests.support.fakes import FakeHarness, FakeSandboxProvider
from tests.support.world import KEY

NUMBER = {"type": "object", "properties": {"size": {"type": "integer"}}, "required": ["size"]}


async def test_closing_a_chat_waits_until_a_sandbox_that_was_being_created_is_gone(world, monkeypatch):
    creating = asyncio.Event()
    create = FakeSandboxProvider.create

    async def create_slowly(provider, spec):
        creating.set()
        try:
            return await asyncio.Event().wait()
        except asyncio.CancelledError:
            sandbox = await create(provider, spec)  # It was too late to stop the platform.
            await asyncio.sleep(0.05)
            await sandbox.stop()
            raise

    @step
    async def pipeline(ws):
        chat = Agent("helper").chat(ws)
        talking = asyncio.create_task(chat.say("Hello."))
        await creating.wait()
        await chat.close()
        stopped = [sandbox.stopped for sandbox in world.sandboxes]
        for reply in (talking, chat.say("Are you still there?")):
            with pytest.raises(MinicombError, match="closed"):
                await reply
        return stopped

    monkeypatch.setattr(FakeSandboxProvider, "create", create_slowly)
    world.agent("helper")
    item = await world.run_one(pipeline)

    assert item.value == [True], item.reason


@pytest.mark.parametrize("cancelled", ["say", "close"])
async def test_a_chat_never_ends_while_its_workspace_is_still_changing(world, monkeypatch, cancelled):
    changing = asyncio.Event()
    events = asyncio.get_running_loop()
    adopt = Workspace.adopt

    def adopt_slowly(ws, other, *patterns):
        events.call_soon_threadsafe(changing.set)
        time.sleep(0.1)
        adopt(ws, other, *patterns)

    @step
    async def pipeline(ws):
        monkeypatch.setattr(Workspace, "adopt", adopt_slowly)  # Not earlier, because the engine adopts files too.
        chat = Agent("writer").chat(ws)
        saying = asyncio.create_task(chat.say("Write page.md."))
        await changing.wait()
        ending = saying if cancelled == "say" else asyncio.create_task(chat.close())
        for _ in range(2):  # Once is not enough: the first one may only end the wait for the thread.
            await asyncio.sleep(0.01)
            ending.cancel()
        await asyncio.wait([ending])
        files = ws.files()
        await asyncio.wait([saying])
        return [ending.cancelled(), files]

    world.agent("writer", lambda turn: turn.write("page.md", "Page."))
    item = await world.run_one(pipeline)

    assert item.value == [True, ["page.md"]], item.reason


async def test_a_turn_that_a_service_broke_off_goes_on_with_the_files_it_left(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write three chapters.")

    def writer(turn):
        for chapter in ("one.md", "two.md", "three.md"):
            if not turn.exists(chapter):
                turn.write(chapter, f"By try {len(world.turns('writer'))}")
                if chapter != "three.md":
                    raise TransientError("the service is overloaded")

    world.agent("writer", writer)
    item = await world.run_one(pipeline)

    assert item.files == {"one.md": "By try 1", "two.md": "By try 2", "three.md": "By try 3"}, item.reason
    first, *others = [turn.message for turn in world.turns("writer")]
    assert all(first in message and message != first for message in others), "it hears that this is not the first try"


async def test_a_turn_that_left_no_folder_is_sent_again_with_the_files_from_before(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Add a line to log.md.")

    def writer(turn):
        if len(world.turns("writer")) == 1:
            shutil.rmtree(turn.folder)
            raise TransientError("the service is overloaded")
        turn.write("log.md", turn.read("log.md") + "Rain.\n")

    world.agent("writer", writer)
    item = await world.run_one(pipeline, {"log.md": "Sun.\n"})

    assert item.files == {"log.md": "Sun.\nRain.\n"}, item.reason


@pytest.mark.parametrize("lost_in", ["turn", "check"])
async def test_a_loop_goes_on_in_another_sandbox_when_its_own_is_lost(world, monkeypatch, lost_in):
    def lose_the_sandbox():
        for method in ("upload", "download"):
            monkeypatch.setattr(world.sandboxes[0], method, fail)

    async def fail(*arguments):
        raise TransientError("the connection was lost")

    @check
    def has_an_end(ws):
        if lost_in == "check" and len(world.turns("writer")) == 1:
            lose_the_sandbox()
        if "The end." not in ws.read("story.md"):
            yield "story.md has no end"

    @step
    async def pipeline(ws):
        guide = ws.fork()
        guide.write("style.md", "Be brief.")
        await Agent("writer").work(ws, "Write story.md.", until=[has_an_end], reading={"guide": guide}, attempts=2)

    def writer(turn):
        if lost_in == "turn" and len(world.turns("writer")) == 2:
            lose_the_sandbox()
            raise TransientError("the connection was lost")
        before = turn.read("story.md") if turn.exists("story.md") else ""
        turn.write("story.md", before + ("The end." if before else (turn.reading / "guide/style.md").read_text()))

    running = []

    def writer_who_looks(turn):
        running.append(world.open_sandboxes)
        writer(turn)

    world.agent("writer", writer_who_looks)
    item = await world.run_one(pipeline)

    assert item.files == {"story.md": "Be brief.The end."}, item.reason
    first, *_, last = world.turns("writer")
    assert last.chat != first.chat
    assert "Write story.md." in last.message and "/reading/guide" in last.message, "it knows nothing of the first chat"
    assert "story.md has no end" in last.message
    assert set(running) == {1}, "a sandbox that cannot be reached may still run, and cost money"
    (call,) = open_record(world.out).item("item").calls
    assert [path.name for path in call.sessions] == ["01-writer.jsonl", "02-writer.jsonl"]


async def test_a_chat_ends_with_its_sandbox_as_soon_as_it_has_a_reply(world):
    @step
    async def pipeline(ws):
        chat = Agent("helper").chat(ws)
        first = await chat.say("My name is Ada.")
        await world.sandboxes[1].stop()
        with pytest.raises(TransientError, match="stopped"):
            await chat.say("What is my name?")
        return first

    async def helper(turn):
        if len(world.sandboxes) == 1:
            await world.sandboxes[0].stop()
            raise TransientError("the connection was lost")
        return "Hello, Ada."

    world.agent("helper", helper)
    item = await world.run_one(pipeline)

    assert item.value == "Hello, Ada.", item.reason
    assert len(world.turns("helper")) == 2, "nobody answers who has forgotten the name"


async def test_problems_that_would_fill_the_chat_are_in_a_file_that_the_agent_can_read(world):
    @check
    def tests_pass(ws):
        yield "Not a text: \udce9.\n" * 5000 + f"{ws.read('state.txt')} is wrong."

    @step
    async def pipeline(ws):
        await Agent("fixer").work(ws, "Fix it.", until=[tests_pass], check_first=True, attempts=2)

    told = []

    def fixer(turn):
        (place,) = re.findall(r"/\S+\.md", turn.message)
        told.append((len(turn.message) < 1000, (turn.reading.parent / place[1:]).read_text().splitlines()[-1]))
        turn.write("state.txt", "Second")

    world.agent("fixer", fixer)
    item = await world.run_one(pipeline, {"state.txt": "First"})

    assert told == [(True, "First is wrong."), (True, "Second is wrong.")], item.reason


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


async def test_files_that_passed_without_another_turn_still_depend_on_the_agent_that_made_them(world):
    broken = True

    @check
    def online(ws):
        if broken:
            raise RuntimeError("the site does not answer")

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[online])
        raise RuntimeError("a bug, so that the item runs every time")

    def writer(turn):
        turn.write("page.md", "Page.")

    world.agent("writer", writer)
    await world.run_one(pipeline)
    broken = False
    await world.run_one(pipeline)
    assert len(world.turns("writer")) == 1
    world.agent("writer", writer, model="writer/2")
    await world.run_one(pipeline)

    assert len(world.turns("writer")) == 2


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


@pytest.mark.parametrize(
    ("end", "costs"),
    [("time limit", [0.25, None]), ("failure", [0.25, None]), ("cancellation", [0.25, None]), ("refusal", [])],
)
async def test_a_turn_that_ends_without_a_result_has_a_cost_that_nobody_knows(world, monkeypatch, end, costs):
    @step
    async def pipeline(ws):
        with suppress(MinicombError, TimeoutError):
            async with asyncio.timeout(0.3 if end == "cancellation" else 20):
                await Agent("helper").chat(ws).say("Look around.")

    async def read(self, output):
        if end != "refusal":
            yield TurnEvent("usage", usage=Usage(100, 20, 0.25))
            yield TurnEvent("tool", "ls")
        if end in ("refusal", "failure"):
            yield TurnEvent("failed", "no credit")
        else:
            await asyncio.Event().wait()

    monkeypatch.setattr(FakeHarness, "read", read)
    world.agent("helper", turn_timeout_s=0.3 if end == "time limit" else 20)
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    events = open_record(world.out).events()
    assert [event.data["cost_usd"] for event in events if event.kind == "usage"] == costs


async def test_a_long_turn_shows_the_cost_of_each_request_as_it_goes(world, monkeypatch):
    @step
    async def pipeline(ws):
        await Agent("helper").chat(ws).say("Look around.")

    async def read(self, output):
        yield TurnEvent("usage", usage=Usage(100, 20, 0.25))
        yield TurnEvent("tool", "ls")
        yield TurnEvent("usage", usage=Usage(150, 30, 0.5))
        yield TurnEvent("reply", "Done.")

    monkeypatch.setattr(FakeHarness, "read", read)
    world.agent("helper")
    await world.run_one(pipeline)

    events = [event for event in open_record(world.out).events() if event.kind in ("usage", "tool")]
    assert [event.data.get("cost_usd", "ls") for event in events] == [0.25, "ls", 0.5]


async def test_a_key_stays_hidden_when_a_request_ends_in_the_middle_of_it(world, monkeypatch):
    @step
    async def pipeline(ws):
        await Agent("helper").chat(ws).say("Look around.")

    async def read(self, output):
        yield TurnEvent("text", f"The key is {KEY[:12]}")
        yield TurnEvent("usage", usage=Usage(100, 20, 0.25))
        yield TurnEvent("text", f"{KEY[12:]}.")
        yield TurnEvent("reply", "Done.")

    monkeypatch.setattr(FakeHarness, "read", read)
    world.agent("helper")
    await world.run_one(pipeline)

    events = open_record(world.out).events()
    assert "".join(event.data["text"] for event in events if event.kind == "text") == "The key is [secret]."


async def test_the_end_of_a_text_that_could_start_a_key_stays_in_its_turn(world):
    @step
    async def pipeline(ws):
        chat = LLM("editor").chat()
        await chat.say("Does it work?")
        await chat.say("How well?")

    world.llm("editor", ["It works", "Fine."])  # The key starts with an s.
    await world.run_one(pipeline)

    events = open_record(world.out).events()
    told = "".join(event.data.get("text", "|") for event in events if event.kind in ("text", "turn_started"))
    assert told == "|It works|Fine."


@pytest.mark.parametrize("reply", ['```json\n{"size": 9}\n```', 'I measured it twice.\n\n```\n{"size": 9}\n```\nDone.'])
async def test_json_in_a_code_block_is_accepted(world, reply):
    @step
    async def pipeline(ws):
        return await LLM("editor").ask("How long is it?", schema=NUMBER)

    world.llm("editor", [reply])

    assert (await world.run_one(pipeline)).value == {"size": 9}


def has_a_title(ws):  # Its author forgot `@check`.
    yield "add a title"


@pytest.mark.parametrize("checks", [[has_a_title], [(check(has_a_title), has_a_title)]])
async def test_a_function_without_check_is_an_error_before_the_model_is_asked(world, checks):
    @step
    async def pipeline(ws):
        with pytest.raises(TypeError, match="has_a_title is not a check"):
            await verify(ws, checks)
        await Agent("writer").work(ws, "Write a page.", until=checks)

    world.agent("writer", lambda turn: turn.write("page.md", "# Bees"))
    item = await world.run_one(pipeline)

    assert (item.status, world.turns("writer"), world.sandboxes) == ("failed", [], [])
    assert "has_a_title is not a check. A function needs `@check` above it." in item.reason


async def test_a_wrong_schema_is_an_error_before_the_model_is_asked(world):
    @step
    async def pipeline(ws):
        await LLM("editor").ask("How long is it?", schema={"type": "nubmer"})

    world.llm("editor", ["9"])
    item = await world.run_one(pipeline)

    assert (item.status, len(world.requests("editor"))) == ("failed", 0)
    assert "nubmer" in item.reason


async def test_a_reply_that_does_not_match_is_not_sent_back_whole(world):
    @step
    async def pipeline(ws):
        return await LLM("editor").ask("Which birds?", schema={"type": "array", "maxItems": 1})

    world.llm("editor", [["heron " * 1000] * 2, ["heron"]])
    item = await world.run_one(pipeline)

    assert item.value == ["heron"], item.reason
    correction = world.requests("editor")[1].messages[-1].text
    assert "maxItems: 1" in correction and len(correction) < 1000


async def test_not_a_number_is_not_a_reply_in_json(world):
    @step
    async def pipeline(ws):
        return await LLM("editor").ask("How good is it?", schema={"type": "number", "maximum": 5})

    world.llm("editor", ["NaN", "4"])

    assert (await world.run_one(pipeline)).value == 4
