"""Agents that go on in their session when their machine is lost, as far as a save has it.

It makes no difference who opened the session: a step, a loop, a rubric or a check.
"""

import asyncio
import json

import pytest

from minicomb import LLM, Agent, Rubric, check, step, verify
from minicomb.engine.line import digest
from minicomb.engine.record import Record
from minicomb.errors import TransientError
from minicomb.pipeline import agent
from tests.support.world import KEY_ENV, score


async def saved(world):
    """Wait until a save has every commit and every whole reply so far, and no session that is over."""

    def holds(place, commits):
        there = {path.parent.name: json.loads(path.read_bytes()) for path in place.glob("views/*/view.json")}
        memos = {name: view["memo"] for name, view in there.items() if view.get("memo") is not None}
        replies = {(name, answer[0]) for name, memo in memos.items() for answer in memo if answer[4] is not None}
        return memos.keys(), {*commits} | replies

    async with asyncio.timeout(10):
        while True:
            await asyncio.sleep(0.03)
            if save := Record(world.out).item("item").kept.save:
                place, now = world.folder / "machines/saves" / save.id, world.sandboxes[-1].place
                sessions, done = holds(place, json.loads((place / "safe.json").read_bytes()))
                sessions_now, done_now = holds(now, [path.stem for path in now.glob("commits/*.json")])
                if sessions <= sessions_now and done_now <= done:
                    return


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


async def test_equal_sessions_that_begin_together_keep_their_order(world, monkeypatch):
    said = [[], []]

    async def slow_at_first(*about):
        if len(world.sandboxes) == 2 and not waited:
            waited.append(True)
            await asyncio.sleep(0.2)
        return await digest(*about)

    @step
    async def pipeline(ws):
        async def ask(answers):
            session = Agent("helper").session(ws, writes=())
            answers.append(await session.say("Think."))
            await session.say("Go on.")

        await asyncio.gather(*map(ask, said))

    async def helper(reply):
        if len(world.replies("helper")) == 4:
            await lose(world)
        return f"Session {reply.session}"

    waited = []
    monkeypatch.setattr(agent, "digest", slow_at_first)
    world.agent("helper", helper)
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    assert [len({*answers}) for answers in said] == [1, 1]
    assert [len(answers) for answers in said] == [2, 2]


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


@pytest.mark.long
@pytest.mark.timeout(120)  # It starts many machines, which took 17 to 27 seconds on GitHub.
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
        async with Agent("helper").session(ws) as session:
            await session.say("Think.")
            if len(world.sandboxes) == 1:
                await lose(world)
                await ws.run("true")

    world.agent("helper", lambda reply: reply.write("page.md", "Rain."))
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    assert len(world.replies("helper")) == 1
    kept = [path.read_text() for path in world.out.rglob("sessions/*")]
    assert len(kept) == 1
    assert "Think." in kept[0]
    landed = [event.reply for event in Record(world.out).events() if event.kind == "committed" and event.reply]
    assert landed == [1, 2], "its files are too"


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
    """The attempt before is in the record, so its judge, which saw the same page, is not asked again."""

    @step
    async def pipeline(ws):
        clear = Rubric(Agent("judge"), {"clear": "It is clear."}, sees="page.md")
        return (await Agent("writer").work(ws, "Write page.md.", until=[clear])).attempts

    async def judge(reply):
        count = len(world.replies("judge"))
        if count == 3:
            await lose(world)
        return {"clear": score(int(count > 1), ("page.md", "Not in the page." if count == 2 else "Rain."))}

    world.agent("writer", lambda reply: reply.write("page.md", "Rain."))
    world.agent("judge", judge)
    item = await world.run_one(pipeline)

    assert item.value == 2, item.reason
    assert sessions(world, "judge") == [1, 2, 2, 2]


@pytest.mark.parametrize(("other", "then"), [("options", "2 "), ("key", "1 1 1 2 ")])
async def test_a_later_run_goes_on_with_all_that_the_same_agent_had_done(world, monkeypatch, other, then):
    """With another key, a new session starts with the files of the last whole reply. The old key may be in what came
    after that, where nothing would replace it."""

    @check
    async def proofread(ws):
        if len(found) == 3 and not is_up:
            raise TransientError("the proofreader is down")
        if len((await ws.read("page.md")).split()) < 4:
            yield "page.md is too short"

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[proofread], attempts=9)

    async def writer(reply):
        add(reply, "page.md", f"{reply.session} ")
        found.append(reply.read("page.md"))
        if len(found) == 1:
            raise TransientError("the service is down")
        if len(found) in (2, 4):
            is_written.set()
            await asyncio.Event().wait()

    async def stop_when_written():
        run = await world.start(pipeline, {"item": {}}, until=is_written)
        run.cancel()
        await asyncio.wait([run])
        is_written.clear()

    found, is_up, is_written = [], [], asyncio.Event()
    world.agent("writer", writer)
    await stop_when_written()
    assert (await world.run_one(pipeline)).status == "failed"
    is_up.append(True)
    await stop_when_written()
    if other == "key":
        monkeypatch.setenv(KEY_ENV, "another-fake-key")
    world.agent("writer", writer, options={"effort": "high"} if other == "options" else {})
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    assert found[:5] == ["1 ", "1 1 ", "1 1 1 ", "1 1 1 1 ", then], "with another key, only the loop goes on"


async def test_a_session_goes_on_when_an_equal_loop_in_another_folder_is_taken_out(world):
    folders, is_written = ["one", "two"], asyncio.Event()

    @step
    async def pipeline(ws):
        for folder in folders:
            await Agent("writer").work(ws.at(folder), "Write page.md.")

    async def writer(reply):
        add(reply, "page.md", f"{reply.session} ")
        if len(world.replies("writer")) == 2:
            is_written.set()
            await asyncio.Event().wait()

    world.agent("writer", writer)
    run = await world.start(pipeline, {"item": {}}, until=is_written)
    run.cancel()
    await asyncio.wait([run])
    folders.remove("one")
    item = await world.run_one(pipeline)

    assert item.files == {"two/page.md": "2 2 "}, item.reason


async def test_equal_loops_side_by_side_do_not_get_the_same_reply(world):
    """The machine is lost while one works, and the replies of the others are in the record already. Then this happens
    again."""
    at_checks, others_are = [], asyncio.Event()

    @check
    async def slow(ws):
        at_checks.append(1)
        if len(at_checks) <= 4:
            if len(at_checks) == 4:
                others_are.set()
            await asyncio.Event().wait()

    @step
    async def pipeline(ws):
        loops = [Agent("writer").work(ws.fork(), "Think of a bird.", until=[slow]) for _ in range(5)]
        return [work.text for work in await asyncio.gather(*loops)]

    async def writer(reply):
        count = len(world.replies("writer"))
        if len(world.sandboxes) <= 2 and (count == 1 or count > 5):
            await others_are.wait()
            await lose(world)
        return f"Bird {count}"

    world.agent("writer", writer)
    item = await world.run_one(pipeline)

    assert len({*item.value}) == 5, item.reason


async def test_a_reply_does_not_count_when_the_checks_say_something_else(world):
    """They find the same problem, but the judge now praises something else."""

    @check
    async def repaired(ws):
        good = Rubric(LLM("judge"), {"color": "It has a good color.", "shape": "It has a good shape."}, sees="page.md")
        await Agent("painter").work(ws, "Paint.", until=[good], check_first=True)

    @step
    async def pipeline(ws):
        await ws.write("page.md", "A bird.")
        (await verify(ws, [repaired])).require()

    async def judge(request):
        count = len(world.requests("judge"))
        if count == 2:
            await lose(world)
            await asyncio.sleep(0.1)
        color = score(1, ("page.md", "A bird."), why="Keep the red." if count == 1 else "Keep the blue.")
        return {"color": color, "shape": score(int(count > 3), ("page.md", "A bird."), why="It is too round.")}

    world.llm("judge", judge)
    world.agent("painter", lambda reply: "Done.")
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    red, blue = [reply.message for reply in world.replies("painter")]
    assert "Keep the red." in red and "Keep the blue." in blue


async def test_a_rejected_loop_that_is_made_again_asks_again(world):
    """It was rejected on a new machine, by its checks alone."""

    lost = []

    @check
    async def good(ws):
        if not lost:
            lost.append(True)
            await lose(world)
            await asyncio.sleep(0.1)
        if len(world.replies("writer")) == 1:
            yield "It is not good."

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write.", until=[good], attempts=1)

    world.agent("writer", lambda reply: "Done.")
    assert (await world.run_one(pipeline)).status == "rejected"
    item = await world.run_one(pipeline, rejected=True)

    assert item.status == "done", item.reason
    assert sessions(world, "writer") == [1, 2]


async def test_a_session_that_is_over_begins_anew_also_when_it_was_opened_after_an_error(world):
    @step
    async def pipeline(ws):
        try:
            raise TransientError("the model of the first choice is down")
        except TransientError:
            async with Agent("helper").session(ws, writes=()) as session:
                await session.say("Think.")
            if len(world.sandboxes) == 1:
                await lose(world, ws)
                await ws.run("true")

    world.agent("helper", lambda reply: "Done.")
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    assert sessions(world, "helper") == [1, 2]
