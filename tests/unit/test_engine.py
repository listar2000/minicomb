"""Steps, runs and resuming: details that the core suite does not reach."""

import asyncio
import contextlib
import functools
import os
import resource
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from minicomb import FileProblem, Reject, TransientError, Workspace, check, step
from minicomb.engine.context import Start, emit, in_thread, llm_settings, plugin, retrying, save_start, saved_call
from minicomb.engine.record import open_record
from minicomb.engine.runner import check_run
from minicomb.errors import SettingsError
from minicomb.protocols import CompletionRequest, Message
from minicomb.settings import AgentSettings, Settings
from minicomb.workspace import copy_folder
from tests.support.world import KEY, read_files, write_files


class TooFewBirds(Reject):
    def __init__(self, seen, *, files):
        super().__init__(f"only {seen} birds", workspace=files)
        self.seen = seen


async def test_a_reused_rejection_is_caught_as_before_and_leaves_the_workspace_alone(world):
    counts = []

    @step
    async def count(ws):
        counts.append(True)
        ws.write("birds.md", "A heron.")
        raise TooFewBirds(1, files=ws.fork())

    @step(needs="map.svg")
    async def travel(ws):
        pass

    @step
    async def pipeline(ws):
        try:
            await count(ws)
        except TooFewBirds as rejection:
            told = [rejection.seen, str(rejection), rejection.workspace.read("birds.md"), ws.files()]
        with pytest.raises(FileProblem, match=r"map\.svg"):
            await travel(ws)
        if world.state.items == {}:
            raise RuntimeError("a bug in the first run")
        return told

    await world.run_one(pipeline)
    item = await world.run_one(pipeline)

    assert item.value == [1, "only 1 birds", "A heron.", []], item.reason
    assert len(counts) == 1


async def test_a_value_that_a_later_run_could_not_read_is_an_error_at_once(world):
    @dataclass
    class Sighting:
        bird: str

    @step
    async def look(ws):
        ws.write("seen.md", "A heron.")
        return Sighting("heron")

    @step
    async def pipeline(ws):
        with pytest.raises(TypeError, match="Sighting"):
            await look(ws)
        return ws.files()

    assert (await world.run_one(pipeline)).value == []


async def test_retries_around_retries_do_not_multiply(world):
    def busy(request):
        raise TransientError("the service is busy")

    async def ask(name):
        await plugin("provider", "fake").complete(CompletionRequest(f"{name}/1", [Message("user", "Hello.")]))

    @step
    async def pipeline(ws):
        async def turn():
            try:
                await ask("clerk")
            except TransientError:
                raise TransientError("the turn failed")  # noqa: B904

        with pytest.raises(TransientError):
            await retrying(turn)
        try:
            await ask("clerk")
        except TransientError:
            await ask("deputy")

    world.llm("clerk", busy)
    world.llm("deputy", [TransientError("a short break"), "Hello."])
    world.limits["retries"] = 2
    item = await world.run_one(pipeline)

    assert len(world.requests("clerk")) == 2 * 3
    assert item.status == "done", "whoever is asked instead gets its own retries"


async def test_a_rejection_in_a_task_group_rejects_the_item(world):
    @step(needs="map.svg")
    async def travel(ws):
        pass

    @step
    async def pipeline(ws):
        async with asyncio.TaskGroup() as group:
            group.create_task(travel(ws))

    item = await world.run_one(pipeline)

    assert (item.status, item.reason) == ("rejected", "travel cannot start without map.svg")


async def test_a_cancelled_task_of_the_pipeline_fails_its_item_and_no_other(world):
    @step
    async def pipeline(ws):
        if ws.exists("tired.md"):
            nap = asyncio.create_task(asyncio.sleep(60))
            asyncio.get_running_loop().call_soon(nap.cancel)
            await nap

    items = await world.run(pipeline, {"heron": {"tired.md": ""}, "owl": {}})

    assert (items["heron"].status, items["owl"].status) == ("failed", "done")


async def test_the_record_follows_a_step_on_a_folder_of_the_items_files(world):
    @step
    async def translate(ws):
        ws.write("page.md", "Der Reiher.")
        ws.remove("notes.md")

    @step
    async def pipeline(ws):
        await translate(ws.at("de"))
        raise RuntimeError("a bug, so that the pipeline itself never finishes")

    item = await world.run_one(pipeline, {"page.md": "The heron.", "de/notes.md": "Reiher?"})

    assert item.files == {"page.md": "The heron.", "de/page.md": "Der Reiher."}


async def test_results_hold_only_what_the_pipeline_makes_and_only_for_items_that_are_done(world):
    enough = 1

    @step
    async def count(ws):
        if len(ws.read("birds.md").split()) < enough:
            raise Reject("too few birds")
        ws.write("draft/notes.md", "Look again.")
        ws.write("maps/pond.svg", "<svg/>")
        ws.write("page.md", ws.read("birds.md"))

    @step(needs="birds.md", makes=["page.md", "maps/"])
    async def pipeline(ws):
        await count(ws)

    items = {"pond": {"birds.md": "heron"}, "lake": {"birds.md": "swan grebe"}, "desert": {"birds.md": ""}}
    await world.run(pipeline, items)
    made = {"maps/pond.svg": "<svg/>", "page.md": "heron"}
    assert read_files(world.out / "results") == {
        **{f"pond/{name}": text for name, text in made.items()},
        **{f"lake/{name}": text for name, text in (made | {"page.md": "swan grebe"}).items()},
    }

    enough = 2
    await world.run(pipeline, items, redo=["count"])
    assert [path.name for path in (world.out / "results").iterdir()] == ["lake"]
    assert open_record(world.out).item("pond").results is None


async def test_without_makes_results_hold_every_file_but_nothing_from_outside(world, tmp_path):
    (tmp_path / "secret.md").write_text("not for the results")

    @step
    async def pipeline(ws):
        ws.write("page.md", "heron")
        ws.write(".index/birds", "1")
        (ws.path / "out.md").symlink_to(tmp_path / "secret.md")

    await world.run_one(pipeline)
    [results] = (world.out / "results").iterdir()
    assert sorted(path.relative_to(results).as_posix() for path in results.rglob("*")) == [
        ".index",
        ".index/birds",
        "page.md",
    ]


async def test_a_call_can_be_saved_when_its_workspace_holds_a_pipe(world):
    async def nothing(start):
        return None

    @step
    async def pipeline(ws):
        os.mkfifo(ws.path / "server.pipe")
        await saved_call("verify", ws, {}, nothing)

    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason


async def test_a_run_never_writes_into_a_folder_of_something_else(world):
    @step
    async def pipeline(ws):
        pass

    world.out.mkdir()
    (world.out / ".env").touch()

    with pytest.raises(SettingsError):
        await world.run_one(pipeline)
    assert [path.name for path in world.out.iterdir()] == [".env"]


async def test_forks_are_deleted_when_their_call_ends_unless_its_rejection_holds_them(world):
    forks = []

    @step
    async def draft(ws):
        forks.extend(ws.fork() for _ in range(3))
        raise Reject("the third is the best", workspace=forks[-1])

    @step
    async def pipeline(ws):
        with pytest.raises(Reject):
            await draft(ws)
        return [fork.path.exists() for fork in forks]

    item = await world.run_one(pipeline)

    assert item.value == [False, False, True], item.reason
    assert not forks[-1].path.exists(), "the item has ended"


async def test_an_event_that_did_not_fit_on_the_disk_spoils_no_other(world):
    @step
    async def pipeline(ws):
        events = world.out / "events.jsonl"
        before = resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (events.stat().st_size + 40, before[1]))
        try:
            with pytest.raises(OSError):
                emit("text", text="A heron stands in the shallow water.")
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, before)
        emit("text", text="It waits.")

    assert (await world.run_one(pipeline)).status == "done"
    record = open_record(world.out)
    assert [event.data["text"] for event in record.events() if event.kind == "text"] == ["It waits."]
    assert record.state().items["item"].status == "done"


async def test_a_call_that_a_crash_left_beside_its_successor_is_never_used(world, monkeypatch):
    attempts, crashed = [], []

    async def loop(start):
        used = start.attempts if start else 0
        attempts.append(used)
        while used < 3:
            used += 1
            await save_start(Start(Workspace(world.items / "item"), used))
            if used == 2 and not crashed:
                crashed.append(True)
                raise RuntimeError("the process dies here")
        return len(attempts)

    @step
    async def pipeline(ws):
        return [await saved_call("writer.work", ws, {}, loop) for _ in range(2)]

    # As if it was killed each time between saving a call and deleting the one that it replaces.
    monkeypatch.setattr("minicomb.engine.record._delete", lambda folder: None)
    await world.run_one(pipeline)
    item = await world.run_one(pipeline)

    assert attempts == [0, 2, 0], "the first call goes on from its second attempt, and the other one starts afresh"
    assert item.value == [2, 3]


async def test_nothing_that_one_item_does_ends_the_others(world):
    @step
    async def call_a_tool(ws):
        await asyncio.to_thread(sys.exit, 0)

    @step
    async def pipeline(ws):
        if ws.exists("tool"):
            await call_a_tool(ws)
        await rest(ws)
        if ws.exists("slip"):
            error = ValueError("no such bird")
            raise Reject(error, problems=[error])
        return {"grains of sand": 10**5000 if ws.exists("beach") else 3}

    @step
    async def rest(ws):
        await asyncio.sleep(0.05)

    items = await world.run(pipeline, {"a": {"tool": ""}, "b": {"beach": ""}, "c": {"slip": ""}, "d": {}})

    assert [items[name].status for name in "abcd"] == ["failed", "failed", "rejected", "done"]
    assert "sys.exit(0)" in items["a"].reason
    assert "digits" in items["b"].reason
    assert (items["c"].reason, items["c"].problems) == ("no such bird", ["no such bird"])


async def test_an_item_that_changes_the_current_folder_for_a_moment_harms_no_other(world, monkeypatch):
    moved, last_ran = asyncio.Event(), asyncio.Event()

    @step
    async def pipeline(ws):
        match ws.read("bird.md"):
            case "heron":
                with contextlib.chdir(ws.path):  # As for a tool that works only on the current folder.
                    moved.set()
                    await asyncio.wait_for(last_ran.wait(), 2)
            case "owl":
                await moved.wait()
            case "wren":  # It starts when the owl has ended, so while the heron is still elsewhere.
                last_ran.set()

    monkeypatch.chdir(world.folder)
    world.items, world.out = Path("items"), Path("record")  # As one types them.
    world.limits["at_once"] = 2
    items = await world.run(pipeline, {bird: {"bird.md": bird} for bird in ("heron", "owl", "wren")})

    assert [item.status for item in items.values()] == ["done"] * 3, items


async def test_a_key_is_replaced_wherever_a_workspace_can_hold_it(world):
    @step
    async def write(ws):
        ws.write(f"{KEY}/{KEY}.md", KEY)
        ws.write("long.txt", "x" * (2**20 - 5) + KEY)
        ws.write("fixed.txt", KEY)
        (ws.path / "fixed.txt").chmod(0o444)
        (ws.path / "file link").symlink_to(f"/tmp/{KEY}")
        (ws.path / "folder link").symlink_to(KEY)

    assert (await world.run_one(write)).status == "done"
    for path in world.out.rglob("*"):
        held = os.readlink(path) if path.is_symlink() else path.read_text() if path.is_file() else ""
        assert KEY not in str(path) and KEY not in held, path
    link = world.out / "items/item/workspace/folder link"
    assert os.readlink(link) == "[secret]"


async def test_a_key_in_a_folder_of_the_users_stays_there(world):
    mine = world.folder / "mine"
    write_files(mine, {".env": KEY})

    @step
    async def look(ws):
        ws.write("seen.md", "A heron.")
        return Workspace(mine)

    @step
    async def around(ws):
        await look(ws)

    @step
    async def pipeline(ws):
        await look(ws)
        await look(Workspace(mine))
        await around(Workspace(mine))

    assert (await world.run_one(pipeline)).status == "done"
    assert read_files(mine) == {".env": KEY, "seen.md": "A heron."}
    assert KEY not in "".join(read_files(world.out).values())


async def test_a_step_that_is_cancelled_while_it_is_saved_leaves_the_workspace_as_it_was(world, monkeypatch):
    saving = threading.Event()

    def slowly(source, target):
        saving.set()
        time.sleep(0.05)
        copy_folder(source, target)

    @step
    async def draft(ws):
        ws.write("draft.md", "A heron.")

    @step
    async def pipeline(ws):
        monkeypatch.setattr("minicomb.engine.record.copy_folder", slowly)
        drafting = asyncio.create_task(draft(ws))
        await asyncio.to_thread(saving.wait)
        drafting.cancel()
        await asyncio.wait([drafting])
        return [drafting.cancelled(), ws.files()]

    assert (await world.run_one(pipeline)).value == [True, []]


async def test_work_in_a_thread_is_finished_however_often_it_is_cancelled():
    finished = []

    def work():
        time.sleep(0.05)
        finished.append(True)

    task = asyncio.create_task(in_thread(work))
    for _ in range(2):
        await asyncio.sleep(0.01)
        task.cancel()
    await asyncio.wait([task])

    assert task.cancelled() and finished == [True]


async def test_a_loop_that_goes_on_depends_on_the_model_that_it_began_with(world):
    begun = []

    async def loop(start):
        begun.append(start and start.attempts)
        if not start:
            llm_settings("writer")
            await save_start(Start(Workspace(world.items / "item"), 1))
            raise RuntimeError("the service is down")

    @step
    async def pipeline(ws):
        await saved_call("writer.work", ws, {}, loop)
        raise RuntimeError("a bug, so that the item runs every time")

    for model in ["writer/1", "writer/1", "writer/2"]:
        world.llm("writer", [], model=model)
        await world.run_one(pipeline)

    assert begun == [None, 1, None]


async def test_a_wrong_call_of_minicomb_is_blamed_on_the_line_of_the_pipeline(world):
    @check
    def names_a_bird(ws, bird="heron"):
        yield from ()

    @step
    async def pipe(ws):
        names_a_bird.bind(brid="kestrel")

    assert "(test_engine.py:" in (await world.run_one(pipe)).reason, "not on a file of minicomb"


@pytest.mark.parametrize("named", [False, True])
def test_a_function_with_some_arguments_set_is_refused_with_what_would_work(named):
    async def draft(ws, bird="heron"): ...

    wren = functools.partial(draft, bird="wren")
    if named:  # A later run would take it for `draft`, and not notice another bird.
        functools.update_wrapper(wren, draft)

    with pytest.raises(TypeError, match=r"a step has to be a function .* pass them when you call the step"):
        step(wren)
    with pytest.raises(TypeError, match=r"a check has to be a function .* use `bind`"):
        check(wren)


async def test_a_solver_may_be_an_agent_that_only_harbor_knows():
    @step
    async def pipeline(ws):
        pass

    settings = Settings(agents={"solver": AgentSettings("solver", harness="terminus-2")})
    assert (await check_run(pipeline, None, settings)).items
