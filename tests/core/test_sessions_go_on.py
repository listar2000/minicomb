"""Agents that go on in their session when their machine is lost, as far as a save has it.

It makes no difference who opened the session: a step, a loop, a rubric or a check.
"""

import asyncio

import pytest

from minicomb import Agent, Rubric, check, step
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
    told = world.replies("helper")[3].message
    assert "Write notes.md." in told and "machine was lost" in told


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


@pytest.mark.parametrize(
    ("other", "asked"), [("message", [1] * 7), ("files", [1] * 7), ("first files", [1] * 4 + [2] * 4)]
)
async def test_what_an_agent_did_counts_only_for_the_same_message_and_files(world, other, asked):
    """Everything after the first difference is asked for again, in the same session if that began alike."""
    starts = []

    @step
    async def pipeline(ws):
        starts.append(ws)
        time = f"{len(starts)}. time"
        if other == "first files":
            await ws.write("note.md", time)
        async with Agent("helper").session(ws, writes="page.md") as session:
            await session.say("Read the files.")
            if other == "files":
                await ws.write("note.md", time)
            await session.say(f"Think, for the {time}." if other == "message" else "Think.")
            await session.say("Write page.md.")
            await session.say("Look at it again.")

    async def helper(reply):
        if "Write page.md." in reply.message:
            add(reply, "page.md", f"{len(world.replies('helper'))} ")
        if "Look at it again." in reply.message and len(starts) == 1:
            await lose(world)

    world.agent("helper", helper)
    item = await world.run_one(pipeline)

    assert sessions(world, "helper") == asked, item.reason
    assert item.files["page.md"] == f"{len(asked) - 1} "


async def test_a_judge_goes_on_after_a_loop_has_begun_anew(world):
    """The attempts before are in the record, so its check runs for the first time on the new machine."""

    @step
    async def pipeline(ws):
        clear = Rubric(Agent("judge"), {"clear": "It is clear."}, sees="page.md")
        return (await Agent("writer").work(ws, "Write page.md.", until=[clear])).attempts

    async def judge(reply):
        page = reply.read("page.md")
        count = len(world.replies("judge"))
        if count == 3:
            await lose(world)
        return {"clear": score(int(page == "Rain 2."), ("page.md", "Not in the page." if count == 2 else page))}

    world.agent("writer", lambda reply: reply.write("page.md", f"Rain {len(world.replies('writer'))}."))
    world.agent("judge", judge)
    item = await world.run_one(pipeline)

    assert item.value == 2, item.reason
    assert sessions(world, "judge") == [1, 2, 2, 2]


async def test_a_stopped_run_goes_on_with_all_that_the_same_agent_had_done(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.")

    async def writer(reply):
        add(reply, "page.md", f"{reply.session} ")
        if len(world.replies("writer")) == 1:
            raise TransientError("the service is down")
        if len(world.replies("writer")) < 4:
            found.append(reply.read("page.md"))
            is_written.set()
            await asyncio.Event().wait()

    found, is_written = [], asyncio.Event()
    world.agent("writer", writer)
    for _ in range(2):
        run = await world.start(pipeline, {"item": {}}, until=is_written)
        run.cancel()
        await asyncio.wait([run])
        is_written.clear()
    world.agent("writer", writer, options={"effort": "high"})
    item = await world.run_one(pipeline)

    assert found == ["1 1 ", "1 1 1 "], item.reason
    assert item.files == {"page.md": "2 "}, "another agent begins anew"
