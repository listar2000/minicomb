"""Loops and chats: what the core suite does not reach."""

import asyncio
import os
import re
from contextlib import suppress

import pytest

from minicomb import LLM, Agent, MinicombError, TransientError, check, step, verify
from minicomb.engine.copies import Copies
from minicomb.engine.record import open_record
from minicomb.engine.waiting import to_the_end
from minicomb.protocols import TurnEvent, Usage
from tests.support.fakes import FakeHarness, FakeSandboxProvider
from tests.support.world import KEY, write_files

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
async def test_the_workspace_does_not_change_any_more_when_a_chat_was_cancelled(world, monkeypatch, cancelled):
    changing = asyncio.Event()
    land = Copies.land

    async def land_slowly(*arguments, **named):
        changing.set()
        await to_the_end(asyncio.sleep(0.1))
        return await land(*arguments, **named)

    @step
    async def pipeline(ws):
        monkeypatch.setattr(Copies, "land", land_slowly)
        chat = Agent("writer").chat(ws)
        saying = asyncio.create_task(chat.say("Write page.md."))
        await changing.wait()
        ending = saying if cancelled == "say" else asyncio.create_task(chat.close())
        for _ in range(2):  # Once is not enough: the first one may only end the wait for the files.
            await asyncio.sleep(0.01)
            ending.cancel()
        await asyncio.wait([ending])
        files = await ws.files()
        await asyncio.sleep(0.15)
        return [ending.cancelled(), saying.done(), files == await ws.files()]

    world.agent("writer", lambda turn: turn.write("page.md", "Page."))
    item = await world.run_one(pipeline)

    assert item.value == [True, True, True], item.reason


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
    assert "What you write to page.md is kept when you stop." in first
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
    assert "Do not change pages/index.md." in seeing


async def test_a_file_that_the_agent_did_not_make_is_a_problem_for_it_and_not_a_check_of_the_pipeline(world):
    @check
    def judged(ws):
        yield from ()

    @step
    async def pipeline(ws):
        work = await Agent("writer").work(ws, "Write page.md.", writes=["page.md", "notes/**"], until=[judged])
        return [result.name for result in work.report.results]

    world.agent("writer", lambda turn: turn.number == 2 and turn.write("page.md", "Page."))
    item = await world.run_one(pipeline)

    assert item.value == ["judged"], item.reason
    assert "there is no page.md" in world.turns("writer")[1].message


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
        return [await Agent("helper").chat(ws).say("Measure it.", schema=NUMBER), await ws.read("notes.md")]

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


# What nobody has repaired yet


@pytest.mark.xfail(strict=True, reason="What a turn did in vain before it broke off is put back, and nobody tells it.")
async def test_an_agent_hears_what_was_put_back_when_its_turn_broke_off(world):
    @check
    def long(ws):
        if len(ws.read("page.md")) < 9:
            yield "page.md is too short"

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", writes="page.md", until=[long])

    def writer(turn):
        tries = len(world.turns("writer"))
        turn.write("page.md", "Herons." if tries < 3 else "Herons wade.")
        if tries == 1:
            turn.write("plan.md", "Mine now.")
            raise TransientError("the service is overloaded")

    world.agent("writer", writer)
    item = await world.run_one(pipeline, {"plan.md": "One page."})

    assert item.files["plan.md"] == "One page.", item.reason
    assert any("again as they were: plan.md" in turn.message for turn in world.turns("writer"))


@pytest.mark.xfail(strict=True, reason="A resumed loop forgets the problems of its last attempt, so it takes one more.")
async def test_patience_counts_the_attempt_before_the_loop_was_cut_off(world):
    @check
    def short(ws):
        yield "page.md is too long"

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[short], attempts=6, patience=2)

    world.agent("writer", lambda turn: turn.write("page.md", "Herons wade."))
    await world.interrupt(pipeline, {"item": {}}, agent="writer", turn=2)
    item = await world.run_one(pipeline)

    assert item.reason == "writer left problems after attempt 2 of 6: page.md is too long"


@pytest.mark.xfail(strict=True, reason="A resumed loop whose files pass returns no text, although the agent wrote one.")
async def test_the_last_message_of_an_agent_outlives_a_loop_that_was_cut_off(world):
    broken = True

    @check
    def online(ws):
        if broken:
            raise RuntimeError("the site does not answer")

    @step
    async def pipeline(ws):
        return (await Agent("writer").work(ws, "Write page.md, and say which bird you chose.", until=[online])).text

    world.agent("writer", lambda turn: turn.write("page.md", "Herons wade.") or "The heron.")
    await world.run_one(pipeline)
    broken = False
    item = await world.run_one(pipeline)

    assert item.value == "The heron.", item.reason


@pytest.mark.xfail(strict=True, reason="S3: a `!` in what one check writes hides the evidence of another.")
async def test_an_agent_finds_the_evidence_of_each_check_whatever_another_leaves_out(world):
    @check(writes=["reports/", "!reports/links.txt"])
    def spelling(ws):
        ws.write("reports/spelling.txt", "Heron has one r.")
        yield "read reports/spelling.txt"

    @check(writes="reports/links.txt")
    def links(ws):
        ws.write("reports/links.txt", "Two are dead.")
        yield "read reports/links.txt"

    @step
    async def pipeline(ws):
        checks = [(spelling, links)]
        await Agent("writer").work(ws, "Write page.md.", sees=[], writes="page.md", until=checks, attempts=2)

    found = []

    def writer(turn):
        turn.write("page.md", "Herons wade.")
        found.append([turn.exists(f"reports/{name}.txt") for name in ("spelling", "links")])

    world.agent("writer", writer)
    await world.run_one(pipeline)

    assert found == [[False, False], [True, True]]


@pytest.mark.xfail(strict=True, reason="The item fails with a `UnicodeEncodeError` instead of asking the agent again.")
async def test_a_problem_can_name_a_file_whose_name_is_no_text(world):
    @check
    def named_well(ws):
        for name in ws.files("page*"):
            if name != "page.md":
                yield f"{name} has to be page.md"

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[named_well])

    def writer(turn):
        wrong = os.fsencode(turn.folder / "page") + b"\xe9.md"
        if turn.number == 1:
            os.close(os.open(wrong, os.O_CREAT))
        else:
            os.rename(wrong, turn.folder / "page.md")

    world.agent("writer", writer)
    item = await world.run_one(pipeline)

    assert (item.status, len(world.turns("writer"))) == ("done", 2), item.reason


@pytest.mark.xfail(strict=True, reason="JSON that is nested too deeply raises `RecursionError` and does not go back.")
async def test_a_reply_that_python_cannot_read_goes_back_like_any_other(world):
    @step
    async def pipeline(ws):
        return await LLM("editor").ask("Which birds?", schema={"type": "array"})

    world.llm("editor", ["[" * 100_000, "[]"])
    item = await world.run_one(pipeline)

    assert item.value == [], item.reason


@pytest.mark.xfail(strict=True, reason="`attempts=0` takes a turn, and `patience=-1` ends the loop after one attempt.")
@pytest.mark.parametrize("numbers", [{"attempts": 0}, {"patience": -1}])
async def test_a_number_that_cannot_work_is_an_error_before_the_agent_is_asked(world, numbers):
    """The settings refuse such a number too."""

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", writes="page.md", **numbers)

    world.agent("writer", [])
    item = await world.run_one(pipeline)

    assert item.status == "failed" and not world.turns("writer")


@pytest.mark.xfail(strict=True, reason="`until=check` is refused with \"'Check' object is not iterable\".")
async def test_a_check_that_is_not_in_a_list_is_an_error_that_says_what_to_change(world):
    """`sees` and `writes` take one pattern or a list, so it is an easy slip."""

    @check
    def short(ws):
        """Nothing is wrong."""

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=short)

    world.agent("writer", ["Done."])
    item = await world.run_one(pipeline)

    assert item.status == "done" or "list" in item.reason


@check
def wrong(ws):
    yield "page.md is wrong"


@step
async def draft(ws):
    await ws.write("page.md", "Herons wade.")


@pytest.mark.filterwarnings("ignore:coroutine .* was never awaited:RuntimeWarning")
@pytest.mark.xfail(strict=True, reason="A call that nobody awaits never runs, and the item is done all the same.")
@pytest.mark.parametrize(
    "forget",
    [lambda ws: Agent("writer").work(ws, "Write page.md."), lambda ws: verify(ws, [wrong]), lambda ws: draft(ws)],
    ids=["work", "verify", "step"],
)
async def test_a_call_that_works_on_a_workspace_and_is_not_awaited_is_an_error_too(world, forget):
    @step
    async def pipeline(ws):
        forget(ws)

    world.agent("writer", [])
    item = await world.run_one(pipeline)

    assert item.status == "failed" and "await" in item.reason


@pytest.mark.xfail(strict=True, reason="The agent finds an empty folder, and nobody says that the name is wrong.")
async def test_a_folder_to_read_that_is_not_there_is_an_error(world):
    """At Modal and Sail, a `Path` that leads to nothing or to a single file is an empty folder too."""

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md as the guide says.", reading={"guide": ws.at("guides")})

    world.agent("writer", ["Done."])
    item = await world.run_one(pipeline, {"guide/style.md": "Short words."})

    assert item.status != "done" and not world.turns("writer")


@pytest.mark.xfail(strict=True, reason="Any text is taken for a name, so a folder can land outside /reading.")
@pytest.mark.parametrize("name", ["../workspace", "", "."])
async def test_a_folder_to_read_needs_a_name_that_stays_in_reading(world, tmp_path, name):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md as the guide says.", reading={name: tmp_path / "home"})

    write_files(tmp_path / "home", {"style.md": "Short words."})
    world.agent("writer", ["Done."])
    item = await world.run_one(pipeline)

    assert item.status == "failed" and not world.turns("writer")


@pytest.mark.xfail(
    strict=True, reason="Only the first 100 names are compared, so a new one behind them is not noticed."
)
async def test_an_agent_hears_of_a_file_in_the_wrong_place_also_after_many_others(world):
    @check
    def good(ws):
        yield "page.md is too short"

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", writes="page.md", until=[good])

    def writer(turn):
        turn.write("page.md", "Herons wade.")
        for n in range(100 if turn.number == 1 else 0):
            turn.write(f"build/{n}.o", "")
        if turn.number == 2:
            turn.write("sources.md", "Where I read about herons.")

    world.agent("writer", writer)
    await world.run_one(pipeline)

    _, second, third = [turn.message for turn in world.turns("writer")]
    assert "build/" in second
    assert "sources.md" in third


@pytest.mark.xfail(
    strict=True, reason="The number of mismatches has no limit, so the correction can be a megabyte long."
)
async def test_a_reply_with_very_many_mismatches_gets_a_short_correction(world):
    @step
    async def pipeline(ws):
        birds = {"type": "array", "items": {"type": "object", "required": ["name"]}}
        return await LLM("editor").ask("Which birds?", schema=birds)

    world.llm("editor", [[{"bird": "heron"}] * 5000, []])
    item = await world.run_one(pipeline)

    assert item.value == [], item.reason
    assert len(world.requests("editor")[1].messages[-1].text) < 50_000
