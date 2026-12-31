"""Loops and sessions: what the core suite does not reach."""

import asyncio
import re
from contextlib import suppress

import pytest

from minicomb import LLM, Agent, MinicombError, TransientError, check, step, verify
from minicomb.engine.files.home import History
from minicomb.engine.record.record import Record
from minicomb.harbor import solve
from minicomb.protocols import ReplyEvent, Usage
from minicomb.waiting import to_the_end
from tests.support.fakes import FakeHarness, FakeSandboxProvider
from tests.support.world import KEY


@pytest.mark.parametrize("end", ["close", "cancel"])
async def test_a_session_that_ends_early_first_stops_a_sandbox_that_was_being_created(world, monkeypatch, end):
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
        session = Agent("helper").session(ws)
        talking = asyncio.create_task(session.say("Hello."))
        await creating.wait()
        if end == "close":
            await session.close()
            with pytest.raises(MinicombError, match="closed"):
                await session.say("Are you still there?")
        else:
            talking.cancel()
            await asyncio.wait([talking])
        return [sandbox.stopped for sandbox in world.sandboxes]

    monkeypatch.setattr(FakeSandboxProvider, "create", create_slowly)
    world.agent("helper")
    item = await world.run_one(pipeline)

    assert item.value == [True], item.reason


async def test_a_reply_that_a_service_broke_off_goes_on_with_the_files_it_left(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write three chapters.")

    def writer(reply):
        for chapter in ("one.md", "two.md", "three.md"):
            if not reply.exists(chapter):
                reply.write(chapter, f"By try {len(world.replies('writer'))}")
                if chapter != "three.md":
                    raise TransientError("the service is overloaded")

    world.agent("writer", writer)
    item = await world.run_one(pipeline)

    assert item.files == {"one.md": "By try 1", "two.md": "By try 2", "three.md": "By try 3"}, item.reason
    first, *others = [reply.message for reply in world.replies("writer")]
    assert all(first in message and message != first for message in others), "it hears that this is not the first try"
    _, version = Record(world.out).versions("item")
    assert version.files["added"] == {"count": 3, "first": ["one.md", "three.md", "two.md"]}, "of all three tries"


async def test_an_agent_hears_once_and_briefly_what_it_did_in_vain(world):
    @check
    def third(ws):
        if ws.read("page.md") != "Try 3":
            yield "page.md is too short"

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", writes="page.md", until=[third])

    def writer(reply):
        reply.write("page.md", f"Try {reply.number}")
        if reply.number == 1:
            reply.write("plan.md", "Mine now.")
            for n in range(20):
                reply.write(f"build/{n}.html", "")
                reply.write(f"{n}.tmp", "")

    world.agent("writer", writer)
    item = await world.run_one(pipeline, {"plan.md": "One page."})

    assert item.files == {"page.md": "Try 3", "plan.md": "One page."}, item.reason
    first, second, third_message = [reply.message for reply in world.replies("writer")]
    assert "You may write to page.md. What you write there is kept when you stop." in first
    assert "again as they were: plan.md." in second
    assert "build/" in second and "build/1.html" not in second, "one name for the whole folder"
    assert "40 files in all" in second and len(second) < 1000
    assert "plan.md" not in third_message and "build/" not in third_message


async def test_an_agent_is_not_told_a_name_that_it_does_not_see(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(
            ws, "Write.", sees=["notes/", "pages/*/"], writes=["pages/", "!pages/index.md", "!pages/key.md"]
        )
        await Agent("writer").work(ws, "Write.", writes=["pages/", "!pages/index.md"])

    world.agent("writer", lambda reply: reply.write("pages/one.md", "Rain."))
    item = await world.run_one(pipeline, {"notes/rain.md": "", "pages/key.md": "", "pages/index.md": ""})

    assert item.status == "done", item.reason
    blind, seeing = [reply.message for reply in world.replies("writer")]
    assert "key.md" not in blind and "index.md" not in blind
    assert "You may write to pages/, but not to pages/index.md." in seeing


async def test_problems_that_would_fill_the_session_are_in_a_file_that_the_agent_can_read(world):
    @check
    def tests_pass(ws):
        yield "page\udce9.md is a name that is not text"
        if ws.read("state.txt") == "First":
            yield "A line of a log.\n" * 5000 + "The first test is wrong."

    @step
    async def pipeline(ws):
        await Agent("fixer").work(ws, "Fix it.", until=[tests_pass], check_first=True, attempts=2)

    def fixer(reply):
        if reply.number == 1:
            (place,) = re.findall(r"/\S+\.md", reply.message)
            told = (reply.reading.parent / place[1:]).read_text()
            assert told.splitlines()[-1] == "The first test is wrong." and len(reply.message) < 1000
        reply.write("state.txt", "Second")

    world.agent("fixer", fixer)
    item = await world.run_one(pipeline, {"state.txt": "First"})

    assert item.status == "rejected", item.reason
    assert "page?.md is a name" in world.replies("fixer")[1].message


async def test_an_agent_that_has_not_begun_does_not_hear_that_its_reply_broke_off(world):
    @check
    def tests_pass(ws):
        if not world.replies("fixer"):  # The first command after this writes the problems into the sandbox.
            world.command_errors.append(TransientError("no connection"))
            yield "This is wrong.\n" * 5000

    @step
    async def pipeline(ws):
        await Agent("fixer").work(ws, "Fix it.", until=[tests_pass], check_first=True)

    world.agent("fixer", lambda reply: "Done.")
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    assert not world.command_errors
    assert "broke off" not in world.replies("fixer")[0].message


@pytest.mark.parametrize(
    ("raised_to", "patience", "reason", "replies"),
    [(1, None, "after attempt 1 of 1", 2), (3, 1, "after attempt 1 of 3", 2), (2, None, "after attempt 2 of 2", 3)],
)
async def test_a_loop_cut_off_after_its_last_reply_ends_as_without_the_break(
    world, raised_to, patience, reason, replies
):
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

    world.agent("writer", lambda reply: reply.write("letter.md", "Dear Ben, " + reply.read("ending.md")) or "To Ben.")
    world.limits["attempts"] = 1
    items = {"signed": {"ending.md": "love, Ada"}, "unsigned": {"ending.md": "love"}}
    await world.run(pipeline, items)
    broken = False
    world.limits["attempts"] = raised_to
    outcomes = await world.run(pipeline, items)

    assert (outcomes["signed"].value, outcomes["unsigned"].status) == ([1, "To Ben."], "rejected"), outcomes
    assert reason in outcomes["unsigned"].reason
    assert len(world.replies("writer")) == replies


async def test_files_that_passed_without_another_reply_still_depend_on_the_agent_that_made_them(world):
    broken = True

    @check
    def online(ws):
        if broken:
            raise RuntimeError("the site does not answer")

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[online])
        raise RuntimeError("a bug, so that the item runs every time")

    def writer(reply):
        reply.write("page.md", "Page.")

    world.agent("writer", writer)
    await world.run_one(pipeline)
    broken = False
    await world.run_one(pipeline)
    assert len(world.replies("writer")) == 1
    world.agent("writer", writer, model="writer/2")
    await world.run_one(pipeline)

    assert len(world.replies("writer")) == 2


async def test_a_loop_is_made_again_when_a_folder_it_reads_has_changed(world, tmp_path):
    guide = tmp_path / "guide"
    guide.mkdir()

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Follow the guide.", reading={"guide": guide})
        raise RuntimeError("a bug, so that the item runs every time")

    world.agent("writer", lambda reply: None)
    for rule in ("Be brief.", "Be brief.", "Be bold."):
        (guide / "style.md").write_text(rule)
        await world.run_one(pipeline)

    assert len(world.replies("writer")) == 2


@pytest.mark.parametrize(("end", "costs"), [("failure", [0.25, None]), ("cancellation", [0.25, None]), ("refusal", [])])
async def test_a_reply_that_ends_without_a_result_has_a_cost_that_nobody_knows(world, monkeypatch, end, costs):
    @step
    async def pipeline(ws):
        with suppress(MinicombError, TimeoutError):
            async with asyncio.timeout(1 if end == "cancellation" else 20):
                await Agent("helper").session(ws).say("Look around.")

    async def read(self, output):
        if end != "refusal":
            yield ReplyEvent("usage", usage=Usage(100, 20, 0.25))
            yield ReplyEvent("tool", "ls")
        if end in ("refusal", "failure"):
            yield ReplyEvent("failed", "no credit")
        else:
            await asyncio.Event().wait()

    monkeypatch.setattr(FakeHarness, "read", read)
    world.agent("helper")
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    events = Record(world.out).events()
    assert [event.data["cost_usd"] for event in events if event.kind == "usage"] == costs


async def test_a_key_stays_hidden_when_a_request_ends_in_the_middle_of_it(world, monkeypatch):
    @step
    async def pipeline(ws):
        await Agent("helper").session(ws).say("Look around.")

    async def read(self, output):
        yield ReplyEvent("text", f"The key is {KEY[:12]}")
        yield ReplyEvent("usage", usage=Usage(100, 20, 0.25))
        yield ReplyEvent("text", f"{KEY[12:]}.")
        yield ReplyEvent("done", "Done.")

    monkeypatch.setattr(FakeHarness, "read", read)
    world.agent("helper")
    await world.run_one(pipeline)

    events = Record(world.out).events()
    assert "".join(event.data["text"] for event in events if event.kind == "text") == "The key is [secret]."


async def test_the_pieces_of_a_text_are_few_events_and_stay_between_the_others_of_their_reply(world, monkeypatch):
    @step
    async def pipeline(ws):
        await asyncio.gather(*(Agent("helper").session(fork).say("Look around.") for fork in (ws.fork(), ws.fork())))

    async def read(self, output):
        for event in (ReplyEvent("tool", "ls"), ReplyEvent("done", "Done.")):
            for n in range(50):
                yield ReplyEvent("text", f"{n} herons. ")
                await asyncio.sleep(0)  # Now the other one writes.
            yield event

    def told(events):
        """What each reply did, with the pieces of each text together, and when the first one came."""
        replies = {}
        for event in events:
            if event.reply:
                did = replies.setdefault(event.reply, [])
                if event.kind == "text" and did and did[-1][0] == "text":
                    did[-1][1] += event.data["text"]
                else:
                    did.append([event.kind, event.data.get("text", ""), event.at])
        return replies

    monkeypatch.setattr(FakeHarness, "read", read)
    world.agent("helper")
    shown = []
    await world.run(pipeline, {"item": {}}, on_event=shown.append)

    kept = Record(world.out).events()
    assert told(kept) == told(shown)
    assert [sum(event.kind == "text" for event in events) < 100 for events in (shown, kept)] == [False, True]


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
        (lambda ws: Agent("writer").session(ws).say("How long is it?", schema={"type": "nubmer"}), "nubmer"),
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

    world.agent("writer", lambda reply: "Done.")
    item = await world.run_one(pipeline, {"page.md": "Page."})

    assert item.status != "done" and told in item.reason
    assert not world.replies("writer")


async def test_a_reply_with_many_long_mismatches_gets_a_short_correction(world):
    @step
    async def pipeline(ws):
        birds = {"type": "array", "items": {"type": "integer"}}
        return await LLM("editor").ask("How many of each?", schema=birds)

    world.llm("editor", [["heron " * 1000] * 500, [9]])
    item = await world.run_one(pipeline)

    assert item.value == [9], item.reason
    assert len(world.requests("editor")[1].messages[-1].text) < 50_000


@pytest.mark.parametrize("cancelled", ["say", "close"])
async def test_the_workspace_does_not_change_any_more_when_a_session_was_cancelled(world, monkeypatch, cancelled):
    changing = asyncio.Event()
    land = History.land

    async def land_slowly(*arguments, **named):
        changing.set()
        await to_the_end(asyncio.sleep(0.1))
        return await land(*arguments, **named)

    @step
    async def pipeline(ws):
        monkeypatch.setattr(History, "land", land_slowly)
        session = Agent("writer").session(ws)
        saying = asyncio.create_task(session.say("Write page.md."))
        await changing.wait()
        ending = saying if cancelled == "say" else asyncio.create_task(session.close())
        for _ in range(2):  # Once is not enough: the first one may only end the wait for the files.
            await asyncio.sleep(0.01)
            ending.cancel()
        await asyncio.wait([ending])
        files = await ws.files()
        await asyncio.sleep(0.15)
        return [ending.cancelled(), saying.done(), files == await ws.files()]

    world.agent("writer", lambda reply: reply.write("page.md", "Page."))
    item = await world.run_one(pipeline)

    assert item.value == [True, True, True], item.reason
