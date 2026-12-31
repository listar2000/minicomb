"""A whole run: items side by side, how each ends, stopping, the pipeline's arguments, and the record."""

import asyncio
import json
import os
from pathlib import Path

import pytest

from minicomb import LLM, Agent, MinicombError, Reject, Rubric, SettingsError, check, step, verify
from minicomb.engine.record import open_record
from minicomb.engine.runner import run_pipeline
from tests.support.world import KEY, KEY_ENV, read_files, score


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
        await ws.write("draft.md", await ws.read("topic.md"))
        await Agent("writer").work(ws, "Edit draft.md.")
        await ws.remove("topic.md")

    world.agent("writer", lambda reply: reply.write("draft.md", reply.read("draft.md") + "!"))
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
        await ws.write("plan.md", "Plan.")

    @step(writes=["draft.md", "plan.md"])
    async def pipeline(ws):
        await prepare(ws)
        await ws.write("draft.md", "Draft.")
        await ws.write("notes.md", "Notes.")
        match await ws.read("kind"):
            case "finished":
                return {"size": 3}
            case "boring":
                raise Reject("nobody would read it", problems=["it is about paint"])
            case "missing":
                await ws.read("topic.md")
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
    made = {"plan.md": "Plan.", "draft.md": "Draft."}
    assert items["finished"].files == made, "it delivers what the pipeline writes"
    everything = {"kind": "bug", "notes.md": "Notes.", **made}
    assert items["bug"].files == everything, "a person can look at what was there when it ended"
    assert {name: item.status for name, item in world.state.items.items()} == {k: v.status for k, v in items.items()}


async def test_a_pipeline_without_agents_needs_no_sandbox(world):
    @check
    def has_title(ws):
        if not ws.read("page.md").startswith("# "):
            yield "page.md has no title"

    @step(writes="page.md")
    async def write(ws):
        await ws.write("page.md", "# " + await LLM("editor").ask("What should the title be?"))

    @step
    async def pipeline(ws):
        before = ws.version
        await write(ws.fork())
        await write(ws)
        clear = Rubric(LLM("editor"), {"clear": "It is clear."}, sees="page.md")
        (await verify(ws, [has_title, clear])).require()
        await ws.at("old").copy("topic.md", of=before)

    verdict = {"clear": score(1, ("page.md", "Rain"))}
    world.llm("editor", lambda request: verdict if request.schema else "Rain")
    item = await world.run_one(pipeline, {"topic.md": "Weather"})

    assert item.status == "done", item.reason
    assert item.files == {"topic.md": "Weather", "page.md": "# Rain", "old/topic.md": "Weather"}
    assert world.sandboxes == []


async def test_a_link_in_what_a_run_delivers_becomes_the_file(world):
    @step(writes="site/")
    async def pipeline(ws):
        await ws.run("mkdir site && ln -s ../style.css ../fonts site/", writes="site/")

    item = await world.run_one(pipeline, {"style.css": "h1 {}", "fonts/one.ttf": "One"})

    assert item.status == "done", item.reason
    output = world.out / "items/item/output"
    assert [path.name for path in output.rglob("*")] == ["site", "style.css"], "a link to a folder is left out"
    assert (output / "site/style.css").read_text() == "h1 {}"


async def test_each_folder_that_a_pattern_delivers_stands_alone(world, tmp_path):
    (tmp_path / "secret.txt").write_text("secret")
    links = {
        "tasks/a/same": "data.txt",
        "tasks/a/file": "../b/run.sh",
        "tasks/a/folder": "../b",
        "tasks/a/tool": "folder/run.sh",
        "tasks/a/draft": "../../draft",
        "tasks/a/all": "../..",
        "tasks/a/outside": str(tmp_path / "secret.txt"),
        "tasks/a/above": "../../../secret.txt",
        "tasks/a/first": "second",
        "tasks/a/second": "../b/deep",
        "tasks/b/back": "../a",
        "tasks/b/deep/up": "..",
        "tasks/b/round": "round",
    }

    @step(writes=["tasks/*/", "!tasks/b/notes.md"])
    async def pipeline(ws):
        await ws.run(
            "chmod +x tasks/b/run.sh; " + "; ".join(f"ln -s {to} {name}" for name, to in links.items()), writes=None
        )

    files = {"tasks/a/data.txt": "A", "tasks/b/run.sh": "B", "tasks/b/deep/one.txt": "One", "tasks/b/notes.md": "Notes"}
    item = await world.run_one(pipeline, {**files, "draft/two.txt": "Two"})

    assert item.status == "done", item.reason
    tasks = world.out / "items/item/output/tasks"
    for name in "a", "b":  # What each has when it is the only one.
        (tasks / name).rename(tmp_path / name)
    a, b = tmp_path / "a", tmp_path / "b"
    assert os.readlink(a / "same") == "data.txt"
    assert os.readlink(a / "first") == "second"
    assert os.readlink(a / "tool") == "folder/run.sh", "a program may look for its files beside where it really is"
    assert not (a / "file").is_symlink()
    assert os.access(a / "file", os.X_OK)
    assert not (a / "folder").is_symlink()
    names = {"data.txt", "same", "file", "folder", "tool", "draft", "first", "second"}
    assert {path.name for path in a.iterdir()} == names
    assert (a / "folder/run.sh").read_text() == "B"
    assert (a / "folder/deep/one.txt").read_text() == "One"
    assert (a / "folder/back/data.txt").read_text() == "A"
    assert (a / "first/one.txt").read_text() == "One"
    assert (a / "draft/two.txt").read_text() == "Two"
    assert {path.name for path in (a / "folder").iterdir()} == {"run.sh", "deep", "back"}
    assert (b / "back/data.txt").read_text() == "A"
    assert os.readlink(b / "deep/up") == ".."
    for path in (path for task in (a, b) for path in task.rglob("*")):
        assert path.resolve(strict=True).is_relative_to(tmp_path / path.relative_to(tmp_path).parts[0])


@pytest.mark.parametrize(
    ("writes", "command", "files", "delivered"),
    [
        (
            ["tasks/*/", "tasks/*/cases/*/"],
            "true",
            {"tasks/a/data/one": "1", "tasks/a/cases/b/input": Path("../../data")},
            {"tasks/a/data/one": "1", "tasks/a/cases/b/input/one": "1"},
        ),
        (
            ["tasks/*/", "lib/one", "!**/private"],
            "true",
            {"tasks/a/lib": Path("../../lib"), "lib/one": "1", "lib/two": "2", "lib/private": "3"},
            {"tasks/a/lib/one": "1", "tasks/a/lib/two": "2", "lib/one": "1"},
        ),
        (
            ["*/", "!input/"],
            "true",
            {"a/one": Path("../input/one"), "a/all": Path("../input"), "input/one": "1"},
            {"a/one": "1", "a/all/one": "1"},
        ),
        (
            ["tasks/*/"],
            "true",
            {"tasks/a/link": Path("../b/data/.."), "tasks/a/one": "1", "tasks/b/data": "2"},
            {"tasks/a/one": "1", "tasks/b/data": "2"},
        ),
        (
            ["tasks/*/"],
            "rm old && echo -n new > old",
            {"tasks/a/first": Path("second"), "tasks/a/second": Path("../../old"), "old": Path("/nowhere")},
            {"tasks/a/first": "new", "tasks/a/second": "new"},
        ),
    ],
    ids=[
        "one in another",
        "without what is left out",
        "right to what is left out",
        "through a file",
        "changed late",
    ],
)
async def test_a_folder_that_stands_alone_gets_what_its_links_lead_to(world, writes, command, files, delivered):
    @step(writes=writes)
    async def pipeline(ws):
        await ws.run(command, writes=None)

    item = await world.run_one(pipeline, files)

    assert item.status == "done", item.reason
    assert item.files == delivered


async def test_an_item_is_not_done_when_links_would_fill_the_disk_or_give_a_file_the_name_of_a_key(world, monkeypatch):
    monkeypatch.setenv(KEY_ENV, "sk-fake/0123456789")

    @step(writes="tasks/*/")
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write.")

    world.agent("writer", lambda reply: "Done.")
    chain = {f"tasks/{n}/next": Path(f"../{n + 1}") for n in range(70)}
    items = await world.run(
        pipeline,
        {
            "disk": {**chain, "tasks/70/one": "1"},
            "key": {"tasks/a/sk-fake": Path("../../lib"), "lib/0123456789": "1"},
        },
    )

    disk, key = items["disk"], items["key"]
    assert disk.status == "failed", "so that a plain resume takes it"
    assert "links add more than 64 copies of folders in each other to tasks/0" in disk.reason
    assert disk.files["tasks/70/one"] == "1", "its workspace is kept"
    assert (key.status, key.files["lib/0123456789"]) == ("rejected", "1")
    assert "[secret]" in key.reason


async def test_an_item_that_takes_too_long_fails(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write.")

    world.limits["item_timeout_s"] = 0.2
    world.agent("writer", lambda reply: asyncio.Event().wait())
    item = await world.run_one(pipeline)

    assert item.status == "failed"
    assert item.reason
    assert world.open_sandboxes == 0


async def test_cancelling_a_run_stops_every_sandbox_and_ends_the_record(world):
    both_work = asyncio.Event()

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write.")

    async def writer(reply):
        if len(world.replies("writer")) == 2:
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
    assert record.events()[-1].data == {"how": "stopped"}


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
    @check(writes="logs/")
    def leaks(ws):
        ws.write("logs/check.log", f"found {KEY}")
        yield f"draft.md holds {KEY}"

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, f"Your key is {KEY}.", writes="draft.md")
        assert await ws.read("draft.md") == "key = [secret]", "the pipeline sees what a resumed run would see"
        await LLM("editor").ask(f"Is {KEY} a key?")
        report = await verify(ws, [leaks])
        await ws.write_json("scores.json", report.as_json())
        await ws.write("note.md", f"key = {KEY}")
        assert await ws.read("note.md") == "key = [secret]"
        await publish(ws, KEY)

    @step
    async def publish(ws, key):
        if await ws.exists("crash"):
            raise RuntimeError(f"{key} was refused")
        return {"key": key}

    def writer(reply):
        reply.write("draft.md", f"key = {KEY}")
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

    def writer(reply):
        look()
        reply.write("draft.md", "Rain. " * (reply.number if reply.session == 1 else 2))
        return f"Reply {reply.number}"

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
    assert (world.state.tokens, world.state.cost_usd) == (4 * 120, pytest.approx(0.04)), "three replies and a question"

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
        return len(await ws.read("draft.md"))

    @step
    async def pipeline(ws):
        await write(ws)
        size = await count(ws)
        await Agent("critic").work(ws, "Review.", until=[has_end], writes="review.md", attempts=1)
        return size

    world.agent("writer", lambda reply: reply.write("draft.md", "A start" if reply.number == 1 else "The end"))
    world.agent("critic", lambda reply: "I would rather not.")
    await world.run(pipeline, {"rainy-day": {}})
    record = open_record(world.out)
    item, folders = record.item("rainy-day"), record.folders("rainy-day")

    assert item.status == "rejected"
    assert item.problems and "review.md" in item.problems[0]
    assert "output" not in folders
    assert read_files(folders["workspace"]) == {"draft.md": "The end"}
    assert [(call.name, call.outcome) for call in item.kept.calls.values()] == [
        ("writer.work", "done"),
        ("count", "done"),
        ("critic.work", "rejected"),
    ]
    messages = json.loads((folders["calls"] / next(iter(item.kept.calls)) / "messages.json").read_text())
    assert [message["role"] for message in messages] == ["user", "assistant", "user", "assistant"]
    assert "draft.md has no end" in messages[2]["text"]
    assert record.state().items["rainy-day"].status == "rejected"
    with pytest.raises(MinicombError, match="rainy-day"):
        record.item("nobody")
    with pytest.raises(MinicombError):
        open_record(world.items)


async def test_two_commands_work_in_one_record_and_never_on_the_same_item(world):
    working, go_on = asyncio.Event(), asyncio.Event()

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write.")

    async def writer(reply):
        if not working.is_set():
            working.set()
            await go_on.wait()

    world.agent("writer", writer)
    world.limits["at_once"] = 1
    run = await world.start(pipeline, {"a": {}, "b": {}, "c": {}}, until=working)

    assert open_record(world.out).live
    second = await run_pipeline(pipeline, world.items, world.out, world.settings)
    assert second.items["c"].status == "done", "it waited for the first command"
    assert "a" not in second.items
    with pytest.raises(SettingsError, match="in use"):
        await run_pipeline(pipeline, world.items, world.out, world.settings, only=["a"])
    go_on.set()

    assert {id: item.status for id, item in (await run).items()} == {"a": "done", "b": "done", "c": "done"}
    assert "c" not in world.state.items
    assert not open_record(world.out).live
    assert len(world.replies("writer")) == 3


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
        return await ws.files()

    chosen = await world.run(pipeline, {"a": {"a.md": ""}, "b": {"b.md": ""}, "c": {}}, only=["b", "c"])
    world.out = world.folder / "another"
    alone = await world.run(pipeline, None)

    assert {name: item.value for name, item in chosen.items()} == {"b": ["b.md"], "c": []}
    assert {name: item.value for name, item in alone.items()} == {"item": []}
