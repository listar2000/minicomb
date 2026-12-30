"""Steps, runs and resuming: details that the core suite does not reach."""

import asyncio
import contextlib
import errno
import functools
import importlib
import os
import resource
import shutil
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from minicomb import Agent, Reject, TransientError, Version, check, step, verify
from minicomb.engine import item
from minicomb.engine.context import emit, llm_settings, plugin, retrying, save_reply, saved_call
from minicomb.engine.record import ItemWriter, open_record
from minicomb.engine.runner import check_run, run_pipeline
from minicomb.engine.secrets import Secrets
from minicomb.errors import FileProblem, MinicombError, SettingsError
from minicomb.pipeline.checks import Checker, CheckResult
from minicomb.protocols import CompletionRequest, Message
from minicomb.settings import AgentSettings, Settings
from minicomb.waiting import in_thread
from tests.support.world import KEY, read_files, write_files


class Named(Checker):
    name = "named"

    async def judge(self, ws):
        return CheckResult(self.name, True)

    def at(self, folder):
        return self


@dataclass
class Fits:
    way: Callable[[int], int]
    name: str = "fits"

    async def judge(self, ws):
        return CheckResult(self.name, self.way(10) == 20)

    def at(self, folder):
        return self


class TooFewBirds(Reject):
    def __init__(self, seen, *, files):
        super().__init__(f"only {seen} birds", version=files)
        self.seen = seen


async def test_a_reused_rejection_is_caught_as_before_and_leaves_the_workspace_alone(world):
    counts = []

    @step
    async def count(ws):
        counts.append(True)
        await ws.write("birds.md", "A heron.")
        raise TooFewBirds(1, files=ws.version)

    @step
    async def pipeline(ws):
        try:
            await count(ws)
        except TooFewBirds as rejection:
            told = [rejection.seen, str(rejection), await rejection.version.read("birds.md"), await ws.files()]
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
        await ws.write("seen.md", "A heron.")
        return Sighting("heron")

    @step
    async def pipeline(ws):
        with pytest.raises(TypeError, match="Sighting"):
            await look(ws)
        return await ws.files()

    assert (await world.run_one(pipeline)).value == []


async def test_retries_around_retries_do_not_multiply(world):
    def busy(request):
        raise TransientError("the service is busy")

    async def ask(name):
        await plugin("provider", "fake").complete(CompletionRequest(f"{name}/1", [Message("user", "Hello.")]))

    @step
    async def pipeline(ws):
        async def reply():
            try:
                await ask("clerk")
            except TransientError:
                raise TransientError("the reply failed")  # noqa: B904

        with pytest.raises(TransientError):
            await retrying(reply)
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
    @step
    async def travel(ws):
        raise Reject("there is no map")

    @step
    async def pipeline(ws):
        async with asyncio.TaskGroup() as group:
            group.create_task(travel(ws))

    item = await world.run_one(pipeline)

    assert (item.status, item.reason) == ("rejected", "there is no map")


async def test_a_cancelled_task_of_the_pipeline_fails_its_item_and_no_other(world):
    @step
    async def pipeline(ws):
        if await ws.exists("tired.md"):
            nap = asyncio.create_task(asyncio.sleep(60))
            asyncio.get_running_loop().call_soon(nap.cancel)
            await nap

    items = await world.run(pipeline, {"heron": {"tired.md": ""}, "owl": {}})

    assert (items["heron"].status, items["owl"].status) == ("failed", "done")


async def test_an_item_that_failed_shows_the_files_that_its_pipeline_had(world):
    @step(writes="page.md")
    async def translate(ws):
        await ws.write("page.md", "Der Reiher.")
        await ws.write("words.md", "Reiher: heron.")

    @step(writes="de/")
    async def pipeline(ws):
        await ws.write("plan.md", "First German.")
        await translate(ws.at("de"))
        raise RuntimeError("a bug, so that the pipeline itself never finishes")

    item = await world.run_one(pipeline, {"page.md": "The heron.", "de/notes.md": "Reiher?"})

    german = {"de/notes.md": "Reiher?", "de/page.md": "Der Reiher."}
    assert item.files == {"page.md": "The heron.", "plan.md": "First German.", **german}


async def test_results_hold_only_what_the_pipeline_writes_and_only_for_items_that_are_done(world):
    enough = 1

    @step
    async def count(ws):
        if len((await ws.read("birds.md")).split()) < enough:
            raise Reject("too few birds")
        await ws.write("draft/notes.md", "Look again.")
        await ws.write("maps/pond.svg", "<svg/>")
        await ws.write("page.md", await ws.read("birds.md"))

    @step(writes=["page.md", "maps/"])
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
    assert "results" not in open_record(world.out).folders("pond")


async def test_a_link_in_the_results_becomes_the_file_that_the_pipeline_had(world, tmp_path):
    """People pass `results/` on, and a link to something that stayed behind would be of no use to them."""
    (tmp_path / "secret.md").write_text("not for the results")

    @step(writes=["*.md", "photos/", "same.txt"])
    async def pipeline(ws):
        await ws.write("photos/2.jpg", "a heron")

    links = {
        "inside.md": Path("page.md"),
        "scratch.md": Path("drafts/last"),
        "drafts/last": Path("third.txt"),
        "drafts/third.txt": "A heron stands there.",
        "same.txt": Path("photos/2.jpg"),
        "out.md": tmp_path / "secret.md",
        "gone.md": Path("nowhere.md"),
        "folder.md": Path("drafts"),
    }
    item = await world.run_one(pipeline, {"page.md": "It rains.", **links})

    assert item.files == {
        "page.md": "It rains.",
        "inside.md": "It rains.",
        "photos/2.jpg": "a heron",
        "same.txt": "a heron",
        "scratch.md": "A heron stands there.",
    }
    results = world.out / "results/item"
    assert (results / "inside.md").is_symlink() and not (results / "scratch.md").is_symlink()


async def test_a_run_never_writes_into_a_folder_of_something_else(world):
    @step
    async def pipeline(ws):
        pass

    world.out.mkdir()
    (world.out / ".env").touch()

    with pytest.raises(SettingsError):
        await world.run_one(pipeline)
    assert [path.name for path in world.out.iterdir()] == [".env"]


async def test_the_folders_that_a_call_fetched_are_deleted_when_it_ends(world):
    folders = []

    @step
    async def look(ws):
        folders.append(await ws.fetch())
        return folders[-1].exists()

    @step
    async def pipeline(ws):
        folders.append(await ws.fetch())
        return [await look(ws), *(folder.exists() for folder in folders)]

    item = await world.run_one(pipeline, {"page.md": "It rains."})

    assert item.value == [True, True, False], item.reason
    assert not folders[0].exists(), "the item has ended"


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


async def test_nothing_that_one_item_does_ends_the_others(world):
    @step
    async def call_a_tool(ws):
        await asyncio.to_thread(sys.exit, 0)

    @step
    async def pipeline(ws):
        if await ws.exists("tool"):
            await call_a_tool(ws)
        await rest(ws)
        if await ws.exists("slip"):
            error = ValueError("no such bird")
            raise Reject(error, problems=[error])
        return {"grains of sand": 10**5000 if await ws.exists("beach") else 3}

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
        match await ws.read("bird.md"):
            case "heron":
                with contextlib.chdir(await ws.fetch()):  # As for a tool that works only on the current folder.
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
    mine = world.folder / "mine"
    write_files(mine, {".env": KEY, "link": Path(f"/tmp/{KEY}")})
    seen = []

    @step
    async def pipeline(ws):
        await ws.write("note.md", KEY)
        with pytest.raises(FileProblem, match="its name holds a key"):
            await ws.write(f"{KEY}/note.md", "1")
        await ws.write("long.txt", "x" * (2**20 - 5) + KEY)
        await ws.copy(mine, "copied")
        seen.append(await ws.read(".env"))
        raise Reject("enough", version=ws.version)

    item = await world.run_one(pipeline, {".env": KEY, "file link": Path(f"/tmp/{KEY}"), "folder link": Path(KEY)})

    assert (item.status, item.reason, seen) == ("rejected", "enough", ["[secret]"])
    for path in world.out.rglob("*"):
        held = os.readlink(path) if path.is_symlink() else path.read_text() if path.is_file() else ""
        assert KEY not in str(path) and KEY not in held, path
    assert os.readlink(world.out / "items/item/workspace/folder link") == "[secret]"
    assert read_files(mine)[".env"] == KEY, "what is the user's stays as it is"


async def test_a_step_that_is_cancelled_while_it_is_saved_leaves_the_workspace_as_it_was(world, monkeypatch):
    saving = threading.Event()
    write_sessions = ItemWriter.write_sessions

    def slowly(self, call, *others, **named):
        saving.set()
        time.sleep(0.05)
        return write_sessions(self, call, *others, **named)

    @step
    async def draft(ws):
        await ws.write("draft.md", "A heron.")

    @step
    async def pipeline(ws):
        monkeypatch.setattr(ItemWriter, "write_sessions", slowly)
        drafting = asyncio.create_task(draft(ws))
        await asyncio.to_thread(saving.wait)
        drafting.cancel()
        await asyncio.wait([drafting])
        return [drafting.cancelled(), await ws.files()]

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

    async def loop(ws, start):
        begun.append(start and start.attempts)
        if not start:
            llm_settings("writer")
            await save_reply(ws, 1, "")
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


async def test_an_item_whose_folder_is_gone_does_not_run_on_an_empty_one(world):
    world.limits["at_once"] = 1

    @step
    async def pipeline(ws):
        shutil.rmtree(world.items / "wren", ignore_errors=True)
        return await ws.files()

    items = await world.run(pipeline, {"owl": {"bird.md": ""}, "wren": {"bird.md": ""}})

    assert items["owl"].status == "done"
    assert items["wren"].status == "failed", items["wren"]


async def test_an_item_whose_folder_cannot_be_read_does_not_end_the_others(world):
    @step
    async def pipeline(ws):
        if await ws.exists("deep"):  # A path that is too long to be read, also by root.
            await asyncio.sleep(0.1)

    write_files(world.items / "heron", {"bird.md": ""})
    write_files(world.items / "owl", {"bird.md": ""})
    folder = os.open(world.items / "owl", os.O_RDONLY)
    for _ in range(20):
        os.mkdir("d" * 250, dir_fd=folder)
        inner = os.open("d" * 250, os.O_RDONLY, dir_fd=folder)
        os.close(folder)
        folder = inner
    os.close(folder)
    await run_pipeline(pipeline, world.items, world.out, world.settings)

    assert {name: item.status for name, item in world.outcomes().items()} == {"heron": "done", "owl": "failed"}


async def test_redo_makes_a_step_again_that_a_check_calls(world):
    measured = []

    @step
    async def measure(ws):
        measured.append(True)

    @check
    async def is_deep(ws):
        await measure(ws)

    @step
    async def pipeline(ws):
        await verify(ws, [is_deep])

    await world.run_one(pipeline)
    await world.run_one(pipeline, redo=["measure"])

    assert len(measured) == 2


async def test_a_value_that_holds_a_key_does_not_change_in_silence(world):
    given = []

    @step
    async def address(ws):
        return f"https://birds.invalid/?key={KEY}"

    @step
    async def look(ws, address):
        given.append(address)

    @step
    async def pipeline(ws):
        await look(ws, await address(ws))
        if not world.state.items:
            raise RuntimeError("a bug in the first run")

    first = await world.run_one(pipeline)
    item = await world.run_one(pipeline)
    assert len(given) == 1 or "key" in f"{first.reason} {item.reason}", given


async def test_a_record_among_the_items_is_no_item(world):
    @step
    async def pipeline(ws):
        pass

    world.out = world.items / "record"
    with contextlib.suppress(SettingsError):  # Refusing it would do as well.
        await world.run(pipeline, {"heron": {"bird.md": ""}})
        state = await run_pipeline(pipeline, world.items, world.out, world.settings)
        assert list(state.items) == ["heron"]


async def test_a_rejection_with_a_key_is_the_same_in_every_run(world):
    told = []

    @step
    async def ask(ws):
        raise Reject(f"{KEY} was refused", problems=[f"no bird knows {KEY}"])

    @step
    async def pipeline(ws):
        try:
            await ask(ws)
        except Reject as rejection:
            told.append((rejection.reason, rejection.problems))
        if not world.state.items:
            raise RuntimeError("a bug in the first run")

    await world.run_one(pipeline)
    await world.run_one(pipeline)
    assert told[0] == told[1]


async def test_a_damaged_commit_of_one_item_does_not_end_the_others(world):
    @step
    async def pipeline(ws):
        await asyncio.sleep(0.05)
        if not world.state.items:
            raise RuntimeError("a bug in the first run")

    await world.run(pipeline, {"heron": {"bird.md": ""}, "owl": {"bird.md": ""}})
    for about in (world.out / "items/owl/history").glob("*/about.json"):
        about.write_bytes(b"")  # As after a power failure.
    items = await world.run(pipeline, {"heron": {"bird.md": ""}, "owl": {"bird.md": ""}})

    assert items["heron"].status == "done"


@pytest.mark.parametrize(
    ("name", "told"), [("run.json", "run.json is damaged"), ("events.jsonl", "line 1, is damaged")]
)
async def test_a_damaged_file_of_the_record_is_named(world, name, told):
    @step
    async def pipeline(ws):
        raise RuntimeError("a bug")

    await world.run_one(pipeline)
    damaged = world.out / name
    damaged.write_bytes(damaged.read_bytes()[4:])
    with pytest.raises(MinicombError, match=told):
        await world.run_one(pipeline)


async def test_a_full_disk_is_no_reason_to_delete_the_history(world, monkeypatch):
    def history_for(provider):
        raise OSError(errno.ENOSPC, "No space left on device")

    @step
    async def pipeline(ws):
        raise RuntimeError("a bug")

    monkeypatch.setattr("minicomb.engine.item.history_for", history_for)
    for _ in range(2):  # The second time, the item has a folder in the record.
        item = await world.run_one(pipeline)
        assert "No space left on device" in item.reason
        assert "damaged" not in item.reason


async def test_a_check_is_made_again_when_the_judge_that_its_class_inherits_changes(world, tmp_path, monkeypatch):
    source = """
from minicomb.pipeline.checks import CheckResult

class Base:
    async def judge(self, ws):
        return CheckResult(self.name, PASSES)

    def at(self, folder):
        return self

class Size(Base):
    name = "size"
"""
    monkeypatch.syspath_prepend(tmp_path)

    def checks(passes):
        (tmp_path / "checks_of_mine.py").write_text(source.replace("PASSES", passes))
        sys.modules.pop("checks_of_mine", None)
        importlib.invalidate_caches()
        return importlib.import_module("checks_of_mine")

    mine = checks("True")

    @step
    async def pipeline(ws):
        report = await verify(ws, [mine.Size()])
        if report.passed:
            raise RuntimeError("a bug")

    first = await world.run_one(pipeline)
    assert "a bug" in first.reason
    mine = checks("False")
    assert (await world.run_one(pipeline)).status == "done"


async def test_a_check_may_inherit_from_the_protocol_of_checks(world):
    @step
    async def pipeline(ws):
        return (await verify(ws, [Named()])).passed

    item = await world.run_one(pipeline)
    assert item.value is True, item.reason


@pytest.mark.parametrize("how", ["kept", "in a task"])
async def test_a_write_after_the_end_of_a_step_is_not_lost_in_silence(world, how):
    kept, late = [], []

    @step
    async def draft(ws):
        async def write():
            await asyncio.sleep(0.02)
            await ws.write("notes.md", "Late.")
            late.append("written")

        kept.append(ws)
        if how == "in a task":
            late.append(asyncio.create_task(write()))

    @step
    async def pipeline(ws):
        await draft(ws)
        if how == "kept":
            await kept[0].write("notes.md", "Late.")
            late.append("written")
        await asyncio.sleep(0.05)
        return await ws.exists("notes.md")

    item = await world.run_one(pipeline)
    assert item.value or "written" not in late, (item, late)


async def test_an_agent_does_not_start_on_the_workspace_of_a_step_that_has_ended(world):
    kept = []
    world.agent("writer", lambda reply: reply.write("page.md", "Birds."))

    @step
    async def draft(ws):
        kept.append(ws)

    @step
    async def pipeline(ws):
        await draft(ws)
        await Agent("writer").work(kept[0], "Write page.md.", writes="page.md")

    item = await world.run_one(pipeline)
    assert "has ended" in item.reason
    assert world.replies("writer") == []


async def test_a_rejected_item_has_the_files_of_its_pipeline_also_when_the_run_was_killed_at_its_end(world):
    @step
    async def pipeline(ws):
        await ws.write("page.md", "Herons wade.")
        raise Reject("no photo of a heron")

    assert (await world.run_one(pipeline)).files == {"page.md": "Herons wade."}

    events = world.out / "events.jsonl"  # As if it was killed before it wrote the last ones.
    events.write_text(
        "".join(line for line in events.open() if '"item_ended"' not in line and '"run_ended"' not in line)
    )
    item = await world.run_one(pipeline)

    assert (item.reason, item.files) == ("no photo of a heron", {"page.md": "Herons wade."})


async def test_a_text_as_the_problems_of_a_rejection_is_one_problem(world):
    @step
    async def pipeline(ws):
        raise Reject("not good enough", problems="no photo")

    assert (await world.run_one(pipeline)).problems == ["no photo"]


OTHERS = {
    "copy": lambda ws, other: ws.copy("page.md", of=other.version),
    "reading": lambda ws, other: Agent("writer").work(ws, "Write.", reading={"other": other.version}),
    "work": lambda ws, other: Agent("writer").work(other, "Write."),
    "run": lambda ws, other: other.run("ls"),
    "value": lambda ws, other: hand_back(ws, other.version),
}


@step
async def hand_back(ws, version):
    return version


@pytest.mark.parametrize("use", OTHERS)
async def test_the_files_of_another_item_are_refused_in_one_sentence(world, use):
    world.agent("writer")
    known, is_known, is_over = [], asyncio.Event(), asyncio.Event()

    @step
    async def pipeline(ws):
        if await ws.exists("page.md"):
            known.append(ws)
            is_known.set()
            await is_over.wait()
            return
        await is_known.wait()
        try:
            await OTHERS[use](ws, known[0])
        finally:
            is_over.set()

    items = await world.run(pipeline, {"one": {"page.md": "Rain."}, "two": {}})

    assert items["one"].status == "done"
    assert "an item can use only its own; give the files as a `Path`" in items["two"].reason


async def test_a_large_file_is_written_without_holding_up_the_others(world, monkeypatch):
    others_go_on, clean = threading.Event(), Secrets.clean_content

    def clean_slowly(secrets, content):
        assert len(content) < 1_000_000 or others_go_on.wait(10), "nothing else went on"
        return clean(secrets, content)

    monkeypatch.setattr(Secrets, "clean_content", clean_slowly)

    @step
    async def pipeline(ws):
        asyncio.get_running_loop().call_later(0.05, others_go_on.set)
        await ws.write("large.txt", "é" * 1_500_000)
        return len(await ws.read("large.txt"))

    assert (await world.run_one(pipeline)).value == 1_500_000


class SolverOfHarbor:
    def __init__(self, logs_dir):
        self.logs_dir = logs_dir

    async def run(self):
        """Harbor's agents have this as a method."""


async def test_a_solver_that_only_harbor_can_make_stops_no_agent(world):
    world.agent("writer", lambda reply: reply.write("page.md", "Rain."))
    world.agent("solver", harness=f"{__name__}:SolverOfHarbor")

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.")

    item = await world.run_one(pipeline)

    assert (item.status, item.files) == ("done", {"page.md": "Rain."}), item.reason


# What a later run takes for the same call


@step
async def double(*given):
    return given[1] * 2


@step
async def of_ten(ws, way):
    return way(10)


def times(number):
    return lambda value: value * number


def at_least(number):
    @check
    def is_long(ws, minimum=number):
        if minimum > 1:
            yield "too short"

    return is_long


async def passes(ws, check):
    return (await verify(ws, [check])).passed


@pytest.mark.parametrize(
    ("use", "expected"),
    [
        (lambda ws, number: double(ws, number), 4),
        (lambda ws, number: of_ten(ws, [lambda value: value + 1, lambda value: value - 1][number - 1]), 9),
        (lambda ws, number: of_ten(ws, times(number)), 20),
        (lambda ws, number: of_ten(ws, lambda value, by=number: value * by), 20),
        (lambda ws, number: passes(ws, Fits(times(number + 1))), False),
        (lambda ws, number: passes(ws, at_least(number)), False),
    ],
    ids=["any arguments", "of one line", "a closure", "a default", "a closure in a check", "a default of a check"],
)
async def test_a_call_with_another_argument_is_made_again(world, use, expected):
    number = 1

    @step
    async def pipeline(ws):
        value = await use(ws, number)
        if number == 1:
            raise RuntimeError("a bug")
        return value

    assert "a bug" in (await world.run_one(pipeline)).reason
    number = 2
    assert (await world.run_one(pipeline)).value == expected


@step
async def appends(ws, seen):
    seen.append("heron")


@step
async def appends_and_rejects(ws, seen):
    seen.append("heron")
    raise Reject("only one bird")


@step
async def appends_a_version(ws, seen):
    await ws.write("a.txt", "two")
    seen.append(ws.version)


@check
async def appends_in_a_check(ws, seen):
    seen.append(await ws.read("a.txt"))


@pytest.mark.parametrize(
    "use",
    [
        appends,
        appends_and_rejects,
        appends_a_version,
        lambda ws, seen: verify(ws, [appends_in_a_check.bind(seen=seen)]),
    ],
)
async def test_a_call_that_changes_its_arguments_does_so_again_or_is_refused(world, use):
    found = []

    @step
    async def pipeline(ws):
        seen = []
        with contextlib.suppress(Reject):
            await use(ws, seen)
        found.append([await one.read("a.txt") if isinstance(one, Version) else one for one in seen])
        if len(found) == 1:
            raise RuntimeError("a bug")

    first = await world.run_one(pipeline, {"a.txt": "one"})
    await world.run_one(pipeline, {"a.txt": "one"})
    assert "a bug" not in first.reason or found[0] == found[1], (first, found)


async def test_a_late_item_does_not_end_the_others(world, monkeypatch):
    """Once its pipeline has ended in time, bringing its files here may take as long as it needs."""

    async def slowly(*given):
        await asyncio.sleep(1.1)
        await fetch(*given)

    fetch = item._fetch
    monkeypatch.setattr(item, "_fetch", slowly)
    world.limits["item_timeout_s"] = 1

    @step
    async def pipeline(ws):
        await ws.write("page.md", "Rain.")

    ended = await world.run(pipeline, {"a": {}, "b": {}})

    assert {id: (one.status, one.files) for id, one in ended.items()} == dict.fromkeys(
        "ab", ("done", {"page.md": "Rain."})
    )


async def test_a_run_that_is_stopped_while_a_late_item_cleans_up_does_not_end_the_item(world):
    cleaning, cleaned = asyncio.Event(), []

    @step
    async def pipeline(ws):
        try:
            await asyncio.sleep(60)
        finally:
            cleaning.set()
            await asyncio.sleep(0.2)
            cleaned.append(True)

    world.limits["item_timeout_s"] = 0.1
    run = await world.start(pipeline, {"a": {}}, until=cleaning)
    run.cancel()
    await asyncio.wait([run])

    assert run.cancelled()
    assert open_record(world.out).state().items["a"].status == "waiting"
    assert cleaned == [True], "it is not cancelled a second time"
