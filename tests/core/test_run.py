"""A whole run: items side by side, how each ends, stopping, the pipeline's arguments, and the record."""

import asyncio

import pytest

from minicomb import LLM, Agent, MinicombError, Reject, SettingsError, check, step, verify
from minicomb.engine.record import open_record
from minicomb.engine.runner import run_pipeline
from tests.support.world import KEY, read_files


async def test_items_run_at_the_same_time_up_to_the_limit(world):
    running, most = 0, 0
    three_running = asyncio.Barrier(3)

    @step
    async def pipeline(ws):
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.wait_for(three_running.wait(), 5)
        await asyncio.sleep(0.05)
        running -= 1

    world.limits["at_once"] = 3
    items = await world.run(pipeline, {f"item-{n}": {} for n in range(6)})

    assert {item.status for item in items.values()} == {"done"}
    assert most == 3


async def test_items_are_kept_apart_and_their_folders_are_never_changed(world):
    @step
    async def pipeline(ws):
        ws.write("draft.md", ws.read("topic.md"))
        await Agent("writer").work(ws, "Edit draft.md.")
        ws.remove("topic.md")

    world.agent("writer", lambda turn: turn.write("draft.md", turn.read("draft.md") + "!"))
    inputs = {"rain": {"topic.md": "Rain"}, "snow": {"topic.md": "Snow"}}
    items = await world.run(pipeline, inputs)

    assert {name: item.files for name, item in items.items()} == {
        "rain": {"draft.md": "Rain!"},
        "snow": {"draft.md": "Snow!"},
    }
    assert read_files(world.items) == {"rain/topic.md": "Rain", "snow/topic.md": "Snow"}


async def test_each_item_ends_with_its_own_status_and_reason(world):
    @step
    async def prepare(ws):
        ws.write("plan.md", "Plan.")

    @step
    async def pipeline(ws):
        await prepare(ws)
        ws.write("draft.md", "Draft.")
        match ws.read("kind"):
            case "finished":
                return {"size": 3}
            case "boring":
                raise Reject("nobody would read it", problems=["it is about paint"])
            case "missing":
                ws.read("topic.md")
            case "bug":
                raise ZeroDivisionError("a bug")

    kinds = ["bug", "boring", "missing", "finished"]
    world.limits["at_once"] = 1
    items = await world.run(pipeline, {kind: {"kind": kind} for kind in kinds})

    assert {kind: items[kind].status for kind in kinds} == {
        "bug": "failed",
        "boring": "rejected",
        "missing": "rejected",
        "finished": "done",
    }
    assert (items["finished"].value, items["finished"].reason) == ({"size": 3}, None)
    assert (items["boring"].reason, items["boring"].problems) == ("nobody would read it", ["it is about paint"])
    assert "topic.md" in items["missing"].reason
    assert "a bug" in items["bug"].reason
    assert items["finished"].files == {"kind": "finished", "plan.md": "Plan.", "draft.md": "Draft."}
    assert items["bug"].files == {"kind": "bug", "plan.md": "Plan."}, "the files after the last step that finished"
    assert {name: item.status for name, item in world.state.items.items()} == {k: v.status for k, v in items.items()}


async def test_an_item_that_takes_too_long_fails(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write.")

    world.limits["item_timeout_s"] = 0.2
    world.agent("writer", lambda turn: asyncio.Event().wait())
    item = await world.run_one(pipeline)

    assert item.status == "failed"
    assert item.reason
    assert world.open_sandboxes == 0


async def test_cancelling_a_run_stops_every_sandbox_and_ends_the_record(world):
    both_work = asyncio.Event()

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write.")

    async def writer(turn):
        if len(world.turns("writer")) == 2:
            both_work.set()
        await asyncio.Event().wait()

    world.agent("writer", writer)
    run = await world.start(pipeline, {"a": {}, "b": {}}, until=both_work)
    run.cancel()
    await asyncio.wait([run])

    assert run.cancelled()
    assert len(world.sandboxes) == 2
    assert world.open_sandboxes == 0
    record = open_record(world.out)
    assert not record.live
    assert record.state().ended_at is not None


async def test_the_settings_give_a_pipeline_its_arguments(world):
    started = []

    @step
    async def pipeline(ws, rounds, style="plain"):
        started.append(True)
        return [rounds, style]

    world.arguments = {"rounds": 2}
    assert (await world.run_one(pipeline)).value == [2, "plain"]

    for arguments in [{}, {"rounds": 2, "colour": "red"}]:
        world.out = world.folder / "another"
        world.arguments = arguments
        with pytest.raises(SettingsError):
            await world.run_one(pipeline)
    assert len(started) == 1


async def test_no_key_is_ever_written_to_the_record(world):
    @check(keeps="logs/")
    def leaks(ws):
        ws.write("logs/check.log", f"found {KEY}")
        yield f"draft.md holds {KEY}"

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, f"Your key is {KEY}.", makes="draft.md")
        assert ws.read("draft.md") == "key = [secret]", "the pipeline sees what a resumed run would see"
        await LLM("editor").ask(f"Is {KEY} a key?")
        report = await verify(ws, [leaks])
        ws.write_json("scores.json", report.as_json())
        await publish(ws, KEY)

    @step
    async def publish(ws, key):
        if ws.exists("crash"):
            raise RuntimeError(f"{key} was refused")
        return {"key": key}

    def writer(turn):
        turn.write("draft.md", f"key = {KEY}")
        return f"I used {KEY}."

    world.agent("writer", writer)
    world.llm("editor", lambda request: f"Yes, {KEY} is")
    items = await world.run(pipeline, {"ends": {}, "fails": {"crash": ""}})

    (endpoint,) = world.endpoints
    assert endpoint.key == KEY, "the endpoint itself gets the key, and serves the whole run"
    assert (items["ends"].status, items["fails"].status) == ("done", "failed")
    assert "[secret]" in items["fails"].reason
    written = [path for path in world.out.rglob("*") if path.is_file()]
    assert [path for path in written if KEY.encode() in path.read_bytes()] == []
    events = open_record(world.out).events()
    text = "".join(event.data["text"] for event in events if event.kind == "text" and event.item == "ends")
    assert text == "I used [secret].Yes, [secret] is", "a key arrives in two parts, and an s could be the start of one"


async def test_the_record_shows_what_happens_as_it_happens(world):
    bug_is_repaired = False
    seen = []

    def look():
        """What `minicomb watch` has to show now."""
        item = open_record(world.out).state().items["item"]
        seen.append((item.steps[-1], item.attempt, item.text, item.problems))

    @check
    def long_enough(ws):
        look()
        if len(ws.read("draft.md")) < 9:
            yield "draft.md is too short"

    @step
    async def draft(ws):
        await Agent("writer").work(ws, "Write draft.md.", until=[long_enough])

    @step
    async def pipeline(ws):
        await draft(ws)
        await draft(ws.fork())
        await LLM("editor").ask("Is it good?")
        if not bug_is_repaired:
            raise RuntimeError("a bug late in the pipeline")

    def writer(turn):
        look()
        turn.write("draft.md", "Rain. " * (turn.number if turn.chat == 1 else 2))
        return f"Reply {turn.number}"

    world.agent("writer", writer)
    world.llm("editor", ["Yes.", "Yes."])
    await world.run_one(pipeline)

    short = ("draft.md is too short",)
    assert seen == [
        ("pipeline/draft", 1, "", ()),
        ("pipeline/draft", 1, "Reply 1", ()),
        ("pipeline/draft", 2, "", short),
        ("pipeline/draft", 2, "Reply 2", short),
        ("pipeline/draft#2", 1, "", ()),
        ("pipeline/draft#2", 1, "Reply 1", ()),
    ]
    assert (world.state.tokens, world.state.cost_usd) == (4 * 120, pytest.approx(0.04)), "three turns and a question"

    bug_is_repaired = True
    await world.run_one(pipeline)
    item = world.state.items["item"]
    assert (item.status, item.reused, item.tokens) == ("done", 2, 5 * 120)


async def test_a_record_tells_how_an_item_went(world):
    @check
    def has_end(ws):
        if "end" not in ws.read("draft.md"):
            yield "draft.md has no end"

    @step
    async def write(ws):
        await Agent("writer").work(ws, "Write draft.md.", until=[has_end])

    @step
    async def count(ws):
        return len(ws.read("draft.md"))

    @step
    async def pipeline(ws):
        await write(ws)
        size = await count(ws)
        await Agent("critic").work(ws, "Review.", until=[has_end], makes="review.md", attempts=1)
        return size

    world.agent("writer", lambda turn: turn.write("draft.md", "A start" if turn.number == 1 else "The end"))
    world.agent("critic", lambda turn: "I would rather not.")
    await world.run(pipeline, {"rainy-day": {}})
    record = open_record(world.out)
    item = record.item("rainy-day")

    assert item.status == "rejected"
    assert item.problems and "review.md" in item.problems[0]
    assert item.workspace.read("draft.md") == "The end"
    assert [(call.name, call.outcome) for call in item.calls] == [
        ("writer.work", "done"),
        ("count", "done"),
        ("critic.work", "rejected"),
    ]
    writing = item.calls[0]
    assert writing.files.read("draft.md") == "The end"
    assert [message.role for message in writing.messages] == ["user", "assistant", "user", "assistant"]
    assert "draft.md has no end" in writing.messages[2].text
    assert record.state().items["rainy-day"].status == "rejected"
    with pytest.raises(MinicombError, match="rainy-day"):
        record.item("nobody")
    with pytest.raises(MinicombError):
        open_record(world.items)


async def test_a_record_in_use_is_live_and_cannot_be_used_twice(world):
    working, go_on = asyncio.Event(), asyncio.Event()

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write.")

    async def writer(turn):
        working.set()
        await go_on.wait()

    world.agent("writer", writer)
    run = await world.start(pipeline, {"item": {}}, until=working)

    assert open_record(world.out).live
    with pytest.raises(SettingsError):
        await run_pipeline(pipeline, world.items, world.out, world.settings)
    go_on.set()

    assert (await run)["item"].status == "done"
    assert not open_record(world.out).live
    assert len(world.turns("writer")) == 1


async def test_a_run_that_makes_no_sense_is_refused_before_anything_starts(world):
    started = []

    @step
    async def first(ws):
        started.append("first")

    @step
    async def second(ws):
        started.append("second")

    await world.run_one(first)
    with pytest.raises(SettingsError):
        await world.run_one(second)

    world.out = world.folder / "another"
    for items, options in [
        ({}, {}),
        ({"a": {}}, {"only": ["b"]}),
        ({"a": {}}, {"redo": ["no_such_step"]}),
    ]:
        with pytest.raises(SettingsError):
            await world.run(first, items, **options)
    assert started == ["first"]


async def test_a_pipeline_can_run_for_some_items_or_for_none(world):
    @step
    async def pipeline(ws):
        return ws.files()

    chosen = await world.run(pipeline, {"a": {"a.md": ""}, "b": {"b.md": ""}, "c": {}}, only=["b", "c"])
    world.out = world.folder / "another"
    alone = await world.run(pipeline, None)

    assert {name: item.value for name, item in chosen.items()} == {"b": ["b.md"], "c": []}
    assert {name: item.value for name, item in alone.items()} == {"item": []}
