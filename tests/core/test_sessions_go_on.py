"""Agents that go on in their session when their machine is lost, as far as a save has it.

It makes no difference who opened the session: a step, a loop, a rubric or a check.
"""

import asyncio

import pytest

from minicomb import Agent, Rubric, Service, check, step
from minicomb.engine.record import open_record
from minicomb.errors import TransientError
from tests.support.world import only_layers, score

pytestmark = only_layers


async def saved(world):
    """Wait until a save has everything that happened so far."""
    last, times = None, 0
    while times < 15:
        await asyncio.sleep(0.03)
        kept = open_record(world.out).item("item").kept.save
        last, times = (kept.id, times + 1) if kept and kept.id == last else (kept and kept.id, 0)


async def lose(world, ws=None):
    """Lose the machine. With a workspace, a save comes before that, because a command beside the reply has ended."""
    if ws:
        await ws.fork().run(f"echo {len(world.sandboxes)} > other.md", writes="other.md")
    await saved(world)
    world.lose_machines()


def add(reply, name, text):
    reply.write(name, (reply.read(name) if reply.exists(name) else "") + text)


def sessions(world, agent):
    return [reply.session for reply in world.replies(agent)]


async def test_a_session_goes_on_in_the_reply_that_the_machine_was_lost_in(world):
    """Two machines are lost in the same reply."""
    at = []

    @step
    async def pipeline(ws):
        at.append(ws)
        async with Agent("helper").session(ws) as session:
            first = await session.say("Read the files.")
            await ws.write("code.md", "code")
            return [first, await session.say("Write notes.md."), await session.say("Now shorten it.")]

    async def helper(reply):
        count = len(world.replies("helper"))
        add(reply, "notes.md", f"{count} ")
        if count in (2, 3):
            await lose(world, at[-1])
        return f"Reply {count}"

    world.agent("helper", helper)
    item = await world.run_one(pipeline)

    assert item.value == ["Reply 1", "Reply 4", "Reply 5"], item.reason
    assert item.files == {"code.md": "code", "notes.md": "1 2 3 4 5 "}
    assert sessions(world, "helper") == [1] * 5
    assert "Write notes.md." in world.replies("helper")[3].message


async def test_a_reply_that_no_save_has_is_asked_for_again(world):
    @step
    async def pipeline(ws):
        session = Agent("helper").session(ws, writes=())
        first = await session.say("One.")
        if len(world.sandboxes) == 1:
            await saved(world)
            world.may_save.clear()
        return [first, await session.say("Two."), await session.say("Three.")]

    def helper(reply):
        if len(world.replies("helper")) == 3:
            world.lose_machines()
        return f"Reply {len(world.replies('helper'))}"

    world.agent("helper", helper)
    item = await world.run_one(pipeline)

    assert item.value == ["Reply 1", "Reply 4", "Reply 5"], item.reason
    assert sessions(world, "helper") == [1] * 5


async def test_another_message_finds_nothing_of_the_replies_that_nobody_asks_for_any_more(world):
    starts = []

    @step
    async def pipeline(ws):
        starts.append(ws)
        session = Agent("helper").session(ws)
        await session.say("Read the files.")
        await session.say(f"Think, for the {len(starts)}. time.")
        if len(starts) == 1:
            await session.say("Write wrong.md.")

    async def helper(reply):
        if "Write wrong.md." in reply.message:
            reply.write("wrong.md", "")
            await lose(world, starts[-1])

    world.agent("helper", helper)
    item = await world.run_one(pipeline)

    assert item.files == {}, item.reason
    assert sessions(world, "helper") == [1] * 4
    assert "for the 2. time" in world.replies("helper")[3].message


async def test_equal_sessions_do_not_take_the_place_of_each_other(world):
    @step
    async def pipeline(ws):
        answers = []
        for _ in range(2):
            async with Agent("helper").session(ws, writes=()) as session:
                answers.append([await session.say("Think."), await session.say("Go on.")])
        return answers

    async def helper(reply):
        if len(world.replies("helper")) == 4:
            await lose(world)
        return f"Session {reply.session}"

    world.agent("helper", helper)
    item = await world.run_one(pipeline)

    # The first one was over, so nobody can go on in it.
    assert item.value == [["Session 3", "Session 3"], ["Session 2", "Session 2"]], item.reason


async def test_a_loop_goes_on_with_the_new_evidence_of_its_checks(world):
    at, runs = [], []

    @check(writes="report.md")
    async def finished(ws):
        runs.append(1)
        await ws.write("report.md", f"Report {len(runs)}")
        if len((await ws.read("page.md")).split()) < 3:
            yield f"page.md is too short, says report {len(runs)}"

    @step
    async def pipeline(ws):
        at.append(ws)
        await Agent("writer").work(ws, "Write page.md.", writes="page.md", until=[finished])

    async def writer(reply):
        count = len(world.replies("writer"))
        found = reply.read("report.md") if reply.exists("report.md") else "none"
        add(reply, "page.md", f"{count}:{found.replace(' ', '-')} ")
        if count == 2:
            await lose(world, at[-1])

    world.agent("writer", writer)
    item = await world.run_one(pipeline)

    assert item.files["page.md"] == "1:none 2:Report-1 3:Report-2 ", item.reason
    assert sessions(world, "writer") == [1, 1, 1]
    assert "says report 2" in world.replies("writer")[2].message


async def test_a_loop_whose_last_reply_no_save_has_goes_on_after_it(world):
    """The record has the reply, and the session in the save has not."""

    @check
    async def finished(ws):
        if len(world.replies("writer")) == 1:
            await saved(world)
            world.may_save.clear()
        elif len(world.replies("writer")) == 2:
            world.lose_machines()
            await asyncio.sleep(0.1)
        if not await ws.exists("page.md"):
            yield f"page.md is not there after {len(world.replies('writer'))} replies"

    @step
    async def pipeline(ws):
        return (await Agent("writer").work(ws, "Write page.md.", until=[finished])).attempts

    def writer(reply):
        if len(world.replies("writer")) == 3:
            reply.write("page.md", "")

    world.agent("writer", writer)
    item = await world.run_one(pipeline)

    assert item.value == 3, item.reason
    assert sessions(world, "writer") == [1, 1, 1]
    assert "after 2 replies" in world.replies("writer")[2].message


@pytest.mark.parametrize("where", ["rubric", "check"])
async def test_a_session_in_a_check_goes_on(world, where):
    @check
    async def tested(ws):
        async with Agent("reader").session(ws, writes=()) as session:
            await session.say("Read page.md.")
            await session.say("What is wrong with it?")

    rubric = Rubric(Agent("reader"), {"clear": "It is clear."}, sees="page.md")

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[rubric if where == "rubric" else tested])

    async def reader(reply):
        if len(world.replies("reader")) == 2:
            await lose(world)
        quote = "Rain is wet." if len(world.replies("reader")) > 1 else "This is not in the page."
        return {"clear": score(1, ("page.md", quote))}

    world.agent("writer", lambda reply: reply.write("page.md", "Rain is wet."))
    world.agent("reader", reader)
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    assert len(world.replies("writer")) == 1
    assert sessions(world, "reader") == [1, 1, 1]


async def test_a_session_that_gets_further_each_time_is_not_given_up(world):
    @step
    async def pipeline(ws):
        session = Agent("helper").session(ws, writes=())
        return [await session.say(f"Question {number}.") for number in range(6)]

    async def helper(reply):
        if len(world.replies("helper")) % 2 == 0:
            await lose(world)
        return "Answer"

    world.agent("helper", helper)
    item = await world.run_one(pipeline)

    assert item.value == ["Answer"] * 6, item.reason
    assert len(world.sandboxes) > 4


async def test_a_session_that_was_found_whole_is_in_the_record(world):
    @step
    async def pipeline(ws):
        async with Agent("helper").session(ws, writes=()) as session:
            await session.say("Think.")
            if len(world.sandboxes) == 1:
                await lose(world)
                await ws.run("true")

    world.agent("helper", lambda reply: "Done.")
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    assert len(world.replies("helper")) == 1
    kept = [path.read_text() for path in (world.out / "items").rglob("sessions/*")]
    assert len(kept) == 1
    assert "Think." in kept[0]


@pytest.mark.parametrize(("is_saved", "asked"), [(True, ["1"]), (False, ["1", "2"])])
async def test_a_service_that_ended_is_only_asked_again_about_other_files(world, is_saved, asked):
    """It ends while the machine is lost. Without a save, the agent writes the page anew, and otherwise."""
    pages = []

    class Print(Service[dict]):
        name = "print"

        async def run(self, job):
            pages.append((job.folder / "page.md").read_text())
            if len(pages) == 1:
                world.lose_machines()
                await asyncio.sleep(0.2)
            return "Printed."

    printed = Print()

    @step
    async def pipeline(ws):
        session = Agent("writer").session(ws)
        await session.say("Write page.md.")
        if is_saved:
            await saved(world)
        await session.say(await printed(ws))

    if not is_saved:
        world.may_save.clear()
    world.agent("writer", lambda reply: reply.write("page.md", str(len(world.replies("writer")))))
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    assert pages == asked
    assert sessions(world, "writer") == ([1, 1] if is_saved else [1, 2, 2])


async def test_a_session_that_a_save_has_in_a_bad_state_starts_anew(world):
    @step
    async def pipeline(ws):
        session = Agent("helper").session(ws)
        return [await session.say("One."), await session.say("Two.")]

    async def helper(reply):
        if len(world.replies("helper")) == 2:
            await saved(world)
            for view in (world.folder / "machines/saves").glob("*/views/*/view.json"):
                view.write_bytes(bytes(100))
            world.lose_machines()
        return f"Session {reply.session}"

    world.agent("helper", helper)
    item = await world.run_one(pipeline)

    assert item.value == ["Session 2", "Session 2"], item.reason


async def test_a_stopped_run_goes_on_in_the_session_unless_the_agent_is_another(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.")

    async def writer(reply):
        add(reply, "page.md", f"{reply.session} ")
        if len(world.replies("writer")) == 1:
            raise TransientError("the service is down")
        if len(world.replies("writer")) < 4:
            await saved(world)
            await asyncio.Event().wait()

    world.agent("writer", writer)
    await world.interrupt(pipeline, {"item": {}}, agent="writer", reply=2)
    await world.interrupt(pipeline, {"item": {}}, agent="writer", reply=3)
    world.agent("writer", writer, options={"effort": "high"})
    item = await world.run_one(pipeline)

    assert item.files == {"page.md": "2 "}, item.reason
    assert sessions(world, "writer") == [1, 1, 1, 2]
