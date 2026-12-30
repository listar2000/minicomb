"""Loops and chats: what the core suite does not reach."""

import asyncio
import re
from contextlib import suppress

import pytest

from minicomb import LLM, Agent, MinicombError, TransientError, check, step, verify
from minicomb.engine.record import open_record
from minicomb.harbor import solve
from minicomb.protocols import TurnEvent, Usage
from tests.support.fakes import FakeHarness, FakeSandboxProvider
from tests.support.world import KEY


@pytest.mark.parametrize("end", ["close", "cancel"])
async def test_a_chat_that_ends_early_first_stops_a_sandbox_that_was_being_created(world, monkeypatch, end):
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
        if end == "close":
            await chat.close()
            with pytest.raises(MinicombError, match="closed"):
                await chat.say("Are you still there?")
        else:
            talking.cancel()
            await asyncio.wait([talking])
        return [sandbox.stopped for sandbox in world.sandboxes]

    monkeypatch.setattr(FakeSandboxProvider, "create", create_slowly)
    world.agent("helper")
    item = await world.run_one(pipeline)

    assert item.value == [True], item.reason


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
    _, version = open_record(world.out).versions("item")
    assert version.files["added"] == {"count": 3, "first": ["one.md", "three.md", "two.md"]}, "of all three tries"


async def test_an_agent_hears_once_and_briefly_what_it_did_in_vain(world):
    @check
    def third(ws):
        if ws.read("page.md") != "Try 3":
            yield "page.md is too short"

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", writes="page.md", until=[third])

    def writer(turn):
        turn.write("page.md", f"Try {turn.number}")
        if turn.number == 1:
            turn.write("plan.md", "Mine now.")
            for n in range(20):
                turn.write(f"build/{n}.html", "")
                turn.write(f"{n}.tmp", "")

    world.agent("writer", writer)
    item = await world.run_one(pipeline, {"plan.md": "One page."})

    assert item.files == {"page.md": "Try 3", "plan.md": "One page."}, item.reason
    first, second, third_message = [turn.message for turn in world.turns("writer")]
    assert "You may write to page.md. What you write there is kept when you stop." in first
    assert "again as they were: plan.md." in second
    assert "build/" in second and "build/1.html" not in second, "one name for the whole folder"
    assert "40 files in all" in second and len(second) < 1000
    assert "plan.md" not in third_message and "build/" not in third_message


async def test_an_agent_is_not_told_a_name_that_it_does_not_see(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write.", sees="notes/", writes=["pages/", "!pages/index.md", "!pages/key.md"])
        await Agent("writer").work(ws, "Write.", writes=["pages/", "!pages/index.md"])

    world.agent("writer", lambda turn: turn.write("pages/one.md", "Rain."))
    item = await world.run_one(pipeline, {"notes/rain.md": "", "pages/key.md": "", "pages/index.md": ""})

    assert item.status == "done", item.reason
    blind, seeing = [turn.message for turn in world.turns("writer")]
    assert "key.md" not in blind and "index.md" not in blind
    assert "You may write to pages/, but not to pages/index.md." in seeing


async def test_problems_that_would_fill_the_chat_are_in_a_file_that_the_agent_can_read(world):
    @check
    def tests_pass(ws):
        yield "page\udce9.md is a name that is not text"
        if ws.read("state.txt") == "First":
            yield "A line of a log.\n" * 5000 + "The first test is wrong."

    @step
    async def pipeline(ws):
        await Agent("fixer").work(ws, "Fix it.", until=[tests_pass], check_first=True, attempts=2)

    def fixer(turn):
        if turn.number == 1:
            (place,) = re.findall(r"/\S+\.md", turn.message)
            told = (turn.reading.parent / place[1:]).read_text()
            assert told.splitlines()[-1] == "The first test is wrong." and len(turn.message) < 1000
        turn.write("state.txt", "Second")

    world.agent("fixer", fixer)
    item = await world.run_one(pipeline, {"state.txt": "First"})

    assert item.status == "rejected", item.reason
    assert "page?.md is a name" in world.turns("fixer")[1].message


@pytest.mark.parametrize(
    ("raised_to", "patience", "reason", "turns"),
    [(1, None, "after attempt 1 of 1", 2), (3, 1, "after attempt 1 of 3", 2), (2, None, "after attempt 2 of 2", 3)],
)
async def test_a_loop_cut_off_after_its_last_turn_ends_as_without_the_break(world, raised_to, patience, reason, turns):
    broken = True

    @check
    def signed(ws):
        if broken:
            raise RuntimeError("a bug in a helper")
        if "Ada" not in ws.read("letter.md"):
            yield "letter.md is not signed"

    @step
    async def pipeline(ws):
        work = await Agent("writer").work(ws, "Write letter.md.", until=[signed], patience=patience)
        return [work.attempts, work.text]

    world.agent("writer", lambda turn: turn.write("letter.md", "Dear Ben, " + turn.read("ending.md")) or "To Ben.")
    world.limits["attempts"] = 1
    items = {"signed": {"ending.md": "love, Ada"}, "unsigned": {"ending.md": "love"}}
    await world.run(pipeline, items)
    broken = False
    world.limits["attempts"] = raised_to
    outcomes = await world.run(pipeline, items)

    assert (outcomes["signed"].value, outcomes["unsigned"].status) == ([1, "To Ben."], "rejected"), outcomes
    assert reason in outcomes["unsigned"].reason
    assert len(world.turns("writer")) == turns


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


@pytest.mark.parametrize(("end", "costs"), [("failure", [0.25, None]), ("cancellation", [0.25, None]), ("refusal", [])])
async def test_a_turn_that_ends_without_a_result_has_a_cost_that_nobody_knows(world, monkeypatch, end, costs):
    @step
    async def pipeline(ws):
        with suppress(MinicombError, TimeoutError):
            async with asyncio.timeout(1 if end == "cancellation" else 20):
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
    world.agent("helper")
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    events = open_record(world.out).events()
    assert [event.data["cost_usd"] for event in events if event.kind == "usage"] == costs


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


async def test_json_in_a_code_block_is_accepted(world):
    @step
    async def pipeline(ws):
        return await LLM("editor").ask("How long is it?", schema={"type": "object"})

    world.llm("editor", ['I measured it twice.\n\n```json\n{"size": 9}\n```\nDone.'])

    assert (await world.run_one(pipeline)).value == {"size": 9}


def has_a_title(ws):  # Its author forgot `@check`.
    yield "add a title"


@check
def fine(ws):
    return None


@pytest.mark.parametrize(
    ("ask", "told"),
    [
        (lambda ws: Agent("writer").work(ws, "Write.", until=[has_a_title]), "has_a_title is not a check"),
        (lambda ws: verify(ws, [(fine, has_a_title)]), "has_a_title is not a check"),
        (lambda ws: Agent("writer").work(ws, "Write.", until=fine), "in a list"),
        (lambda ws: Agent("writer").work(ws, "Write.", attempts=0), "`attempts`"),
        (lambda ws: Agent("writer").work(ws, "Write.", reading={"guide": ws.at("guides")}), "guide"),
        (lambda ws: Agent("writer").work(ws, "Write.", reading={"../workspace": ws.version}), "../workspace"),
        (lambda ws: Agent("writer").chat(ws).say("How long is it?", schema={"type": "nubmer"}), "nubmer"),
        (lambda ws: solve(ws, LLM("writer"), times=1), 'as in `Agent("solver")`'),
    ],
    ids=[
        "no @check",
        "no @check in verify",
        "no list",
        "attempts",
        "nothing to read",
        "name to read",
        "schema",
        "solver",
    ],
)
async def test_a_call_that_cannot_work_is_an_error_before_the_agent_is_asked(world, ask, told):
    @step
    async def pipeline(ws):
        await ask(ws)

    world.agent("writer", lambda turn: "Done.")
    item = await world.run_one(pipeline, {"page.md": "Page."})

    assert item.status != "done" and told in item.reason
    assert not world.turns("writer")


async def test_a_reply_with_many_long_mismatches_gets_a_short_correction(world):
    @step
    async def pipeline(ws):
        birds = {"type": "array", "items": {"type": "integer"}}
        return await LLM("editor").ask("How many of each?", schema=birds)

    world.llm("editor", [["heron " * 1000] * 500, [9]])
    item = await world.run_one(pipeline)

    assert item.value == [9], item.reason
    assert len(world.requests("editor")[1].messages[-1].text) < 50_000
