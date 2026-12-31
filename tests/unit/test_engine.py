"""Steps, runs and resuming: details that the core suite does not reach."""

import asyncio
import contextlib
import errno
import functools
import importlib
import resource
import shutil
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from minicomb import Agent, Reject, TransientError, check, step, verify
from minicomb.engine.record.inputs import Entry
from minicomb.engine.record.record import ItemWriter, Record, new_run, write_input_file
from minicomb.engine.run.context import emit, plugin, retrying
from minicomb.engine.run.runner import How, resume, run_pipeline
from minicomb.engine.secrets import Secrets
from minicomb.errors import MinicombError, SettingsError
from minicomb.pipeline.checks import CheckResult
from minicomb.protocols import CompletionRequest, Message
from minicomb.waiting import in_thread
from tests.support.world import KEY, write_files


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
        super().__init__(f"only {seen} birds", problems="look again", version=files)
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
            told = [rejection.seen, str(rejection), rejection.problems]
            told += [await rejection.version.read("birds.md"), await ws.files()]
        if world.state.items == {}:
            raise RuntimeError("a bug in the first run")
        return told

    await world.run_one(pipeline)
    item = await world.run_one(pipeline)

    assert item.value == [1, "only 1 birds", ["look again"], "A heron.", []], item.reason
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


async def test_a_cancelled_task_of_the_pipeline_fails_its_item_and_no_other(world):
    @step
    async def pipeline(ws):
        if await ws.exists("tired.md"):
            nap = asyncio.create_task(asyncio.sleep(60))
            asyncio.get_running_loop().call_soon(nap.cancel)
            await nap

    items = await world.run(pipeline, {"heron": {"tired.md": ""}, "owl": {}})

    assert (items["heron"].status, items["owl"].status) == ("failed", "done")


async def test_an_item_that_is_rejected_after_all_has_no_output_any_more(world):
    enough = 1

    @step
    async def count(ws):
        if len((await ws.read("birds.md")).split()) < enough:
            raise Reject("too few birds")

    @step(writes="birds.md")
    async def pipeline(ws):
        await count(ws)

    items = {"pond": {"birds.md": "heron"}, "lake": {"birds.md": "swan grebe"}}
    ran = await world.run(pipeline, items)
    assert {id: item.files["birds.md"] for id, item in ran.items()} == {"pond": "heron", "lake": "swan grebe"}

    enough = 2
    await world.run(pipeline, items, redo=["count"])
    record = Record(world.out)
    assert [id for id in items if "output" in record.folders(id)] == ["lake"]


async def test_the_folders_that_a_call_fetched_are_deleted_when_it_ends(world):
    @step
    async def look(ws):
        return str(await ws.fetch())

    @step
    async def pipeline(ws):
        return Path(await look(ws)).exists()

    assert (await world.run_one(pipeline, {"page.md": "It rains."})).value is False


async def test_an_event_that_did_not_fit_on_the_disk_spoils_no_other(world):
    @step
    async def pipeline(ws):
        events = world.out / "item/events.jsonl"
        before = resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (events.stat().st_size + 40, before[1]))
        try:
            with pytest.raises(OSError):
                emit("text", text="A heron stands in the shallow water.")
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, before)
        emit("text", text="It waits.")

    assert (await world.run_one(pipeline)).status == "done"
    record = Record(world.out)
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


async def test_an_item_that_changes_the_current_folder_harms_no_other(world, monkeypatch):
    @step
    async def pipeline(ws):  # As for a tool that works only on the current folder.
        monkeypatch.chdir(world.folder.parent if await ws.exists("tool") else world.folder)

    monkeypatch.chdir(world.folder)
    world.items, world.records = Path("items"), Path("records")  # As one types them.
    world.limits["at_once"] = 1  # So the owl starts while the heron's folder is the current one.
    items = await world.run(pipeline, {"heron": {"tool": ""}, "owl": {"bird.md": ""}})

    assert [item.status for item in items.values()] == ["done", "done"], items


async def test_a_key_that_lies_across_two_pieces_of_a_file_is_replaced(world):
    @step
    async def pipeline(ws):
        await ws.write("long.txt", "x" * (2**20 - 5) + KEY)  # Files are read a megabyte at a time.

    item = await world.run_one(pipeline)

    assert item.files["long.txt"].endswith("x[secret]")
    held = [path for path in world.out.rglob("*") if path.is_file() and KEY.encode() in path.read_bytes()]
    assert held == []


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


async def test_a_wrong_call_of_minicomb_is_blamed_on_the_line_of_the_pipeline(world):
    @check
    def names_a_bird(ws, bird="heron"):
        yield from ()

    @step
    async def pipe(ws):
        names_a_bird.bind(brid="kestrel")

    assert "(test_engine.py:" in (await world.run_one(pipe)).reason, "not on a file of minicomb"


def test_a_function_with_some_arguments_set_is_refused_with_what_would_work():
    async def draft(ws, bird="heron"): ...

    # A later run would take it for `draft`, and not notice another bird.
    wren = functools.update_wrapper(functools.partial(draft, bird="wren"), draft)

    with pytest.raises(TypeError, match=r"a step has to be a function .* pass them when you call the step"):
        step(wren)
    with pytest.raises(TypeError, match=r"a check has to be a function .* use `bind`"):
        check(wren)


async def test_an_item_whose_input_is_gone_does_not_run_on_an_empty_workspace(world):
    @step
    async def pipeline(ws):
        return await ws.files()

    before = await world.run(pipeline, {"owl": {"bird.md": ""}, "wren": {}})
    shutil.rmtree(world.out / "owl/input")
    after = await world.run(pipeline, None, redo=["pipeline"])

    assert after["wren"] == before["wren"], "a folder without files is an input too"
    assert after["owl"].status == "failed"
    assert "/owl/input is gone" in after["owl"].reason


async def test_an_item_does_not_go_on_with_half_of_its_input(world):
    """As when a record was copied, and not all of it arrived. Its saved call would not fit, so it would be paid
    again, and with another result."""
    calls = []

    @step
    async def count(ws):  # It changes no files, so nothing of it is in the history.
        calls.append(await ws.files())
        return len(calls[-1])

    @step
    async def pipeline(ws):
        found = await count(ws)
        assert is_fixed
        return found

    is_fixed = False
    assert (await world.run_one(pipeline, {"a.md": "", "b.md": ""})).status == "failed"
    is_fixed, half = True, world.out / "item/input/b.md"
    half.unlink()
    for _ in range(2):
        item = await world.run_one(pipeline)
        assert item.status == "failed", "so it goes on when the input is whole again"
        assert "/item/input or `input=` in the pipeline has changed" in item.reason
    half.touch()
    pipeline.input = "given/"
    assert "`input=` in the pipeline has changed" in (await world.run_one(pipeline)).reason
    pipeline.input = "./"
    assert (await world.run_one(pipeline)).value == 2
    assert len(calls) == 1


async def test_items_with_different_keys_do_not_go_on_together(world, monkeypatch):
    """The keys of a command are in the machines of all its items."""

    @step
    async def pipeline(ws): ...

    await world.run(pipeline, {"owl": {}, "wren": {}, "crow": {}})
    before = {path: path.read_bytes() for path in world.out.rglob("*") if path.is_file()}
    monkeypatch.setenv("BIRD_KEY", "sk-bird-0123456789")
    plain = How(pipeline, world.settings)
    world.agent("writer", pass_env=["BIRD_KEY"])
    hows = {"owl": plain, "wren": How(pipeline, world.settings), "crow": plain}
    with pytest.raises(
        SettingsError, match=r"wren: with other keys than the rest.*\n\n  minicomb resume wren --records .*/records$"
    ):
        await resume(world.out, hows, redo=["pipeline"])
    assert {path: path.read_bytes() for path in world.out.rglob("*") if path.is_file()} == before
    assert (await resume(world.out, hows, "wren", redo=["pipeline"])).items["wren"].status == "done"


async def test_a_run_does_not_begin_before_it_has_a_copy_of_every_item(world, monkeypatch):
    """Whatever breaks the copying off, nothing is left that looks like a run, and the same command starts it."""

    @step
    async def pipeline(ws):
        return await ws.read("bird.md")

    async def refused(says, error=SettingsError):
        with pytest.raises(error, match=says):
            await world.run(pipeline, items)
        assert not [*(world.records / "runs").iterdir()]

    items = {"owl": {"bird.md": "An owl"}, "wren": {"bird.md": f"key = {KEY}", "link": Path(f"/{KEY}")}}
    with monkeypatch.context() as patch:
        patch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
        await refused("has 1 MB too little")
    with monkeypatch.context() as patch:
        patch.setattr("minicomb.engine.secrets.Secrets.clean_files", lambda *_: 1 / 0)
        await refused("division", ZeroDivisionError)
    items["owl"][f"{KEY}.md"] = ""
    await refused(r"owl/\[secret\].md cannot be kept")
    del items["owl"][f"{KEY}.md"]
    items[KEY] = {}
    await refused(r"\[secret\] cannot be kept")
    del items[KEY]
    given = Entry(folder=world.items / "wren")
    for output, says in ((KEY, r'the name "\[secret\]"'), ("Wren", 'two items have the output "Wren"')):
        with pytest.raises(SettingsError, match=says):
            await world.start_run(pipeline, [replace(given, output="wren"), replace(given, output=output)])
    for name in (f"my-{KEY}", "wren"):
        with pytest.raises(SettingsError, match="a name was drawn that holds a key or is an output already"):
            await world.start_run(pipeline, [replace(given, output="wren"), given], ["owl", name])
    inside = world.items / KEY / "records"
    write_files(inside, {"runs/owl/input.json": ""})
    with pytest.raises(SettingsError, match=r"\[secret\]/records is where the runs are"):
        await run_pipeline(pipeline, [Entry(folder=inside)], inside, world.settings)
    assert not [*(world.records / "runs").iterdir()]

    outcomes = await world.run(pipeline, items)
    assert [outcomes[id].value for id in items] == ["An owl", "key = [secret]"]
    copy = world.out / "wren/input"
    assert ((copy / "bird.md").read_text(), str((copy / "link").readlink())) == ("key = [secret]", "/[secret]")


async def test_a_start_that_is_killed_leaves_no_key_in_the_record(world, monkeypatch):
    @step
    async def pipeline(ws): ...

    def look_and_clean(secrets, folder):
        written.append(
            [path for path in world.records.rglob("*") if path.is_file() and KEY.encode() in path.read_bytes()]
        )
        clean(secrets, folder)

    written, clean = [], Secrets.clean_files
    monkeypatch.setattr(Secrets, "clean_files", look_and_clean)
    write_files(world.items, {"owl.md": KEY, "wren/bird.md": KEY})
    given = [Entry(file=world.items / "owl.md"), Entry(folder=world.items / "wren")]
    await world.start_run(pipeline, given, ["owl", "wren"])
    assert written[:2] == [[], []]


async def test_the_place_of_an_input_cannot_hold_a_key(world):
    @step(input=f"{KEY}/")
    async def pipeline(ws):
        pass

    pipeline.name = f"draw_{KEY}"
    with pytest.raises(SettingsError, match=r"the name in `input=` of draw_\[secret\] holds a key"):
        await world.run_one(pipeline, {"bird.md": "An owl"})
    assert not world.out.exists()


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


async def test_a_value_or_a_rejection_with_a_key_is_the_same_in_every_run(world):
    told = []

    @step
    async def address(ws):
        return f"https://birds.invalid/?key={KEY}"

    @step
    async def ask(ws, address):
        raise Reject(f"{address} was refused", problems=[f"no bird knows {KEY}"])

    @step
    async def pipeline(ws):
        given = await address(ws)
        try:
            await ask(ws, given)
        except Reject as rejection:
            told.append((given, rejection.reason, rejection.problems))
        if not world.state.items:
            raise RuntimeError("a bug in the first run")

    await world.run_one(pipeline)
    await world.run_one(pipeline)
    assert len(told) == 2 and told[0] == told[1]


async def test_a_folder_with_the_records_in_it_is_an_input_without_their_runs(world):
    @step
    async def pipeline(ws):
        return await ws.files()

    write_files(world.folder, {"bird.md": "", "records/mine.md": "", f"records/runs/calm-red-owl/{KEY}.md": ""})
    world.agent("writer")  # So that the key is known, and no file of an input may have it in its name.
    state = await world.start_run(pipeline, [Entry(folder=world.folder)])
    assert state.items["item"].ended["value"] == ["input/bird.md", "input/records/mine.md"]
    for folder in ("records", "records/runs"):
        with pytest.raises(SettingsError, match="is where the runs are"):
            await world.start_run(pipeline, [Entry(folder=world.folder / folder)])


def test_starts_at_the_same_time_share_no_name_and_only_a_killed_one_is_cleaned_up(tmp_path, monkeypatch):
    names = iter(["calm-red-owl", "calm-red-newt", "calm-red-owl", "calm-red-newt", "big-red-owl", "big-red-newt"])
    start = ".minicomb-start-"
    monkeypatch.setattr("minicomb.engine.record.names.draw", lambda: next(names))
    runs = tmp_path / "runs"
    write_files(
        runs,
        {f"{start}old-red-owl/old-red-newt/events.jsonl": "", ".new-red-owl/input.json": "", f"{start}notes/mine": ""},
    )
    with new_run(tmp_path, 1) as (first, items), new_run(tmp_path, 1) as (second, others):
        assert [first.name, *items, second.name, *others] == [
            f"{start}calm-red-owl",
            "calm-red-newt",
            f"{start}big-red-owl",
            "big-red-newt",
        ]
        assert {path.name for path in runs.iterdir()} == {".new-red-owl", f"{start}notes", first.name, second.name}
        for new in (first, second):
            write_input_file(new, {}, Secrets([]))
    there = {".new-red-owl", f"{start}notes", "calm-red-owl", "big-red-owl"}
    assert {path.name for path in runs.iterdir()} == there, "a run that someone has hidden stays"

    names = iter(["tiny-red-owl", "no/folder"])  # As when the disk is full by then.
    with pytest.raises(FileNotFoundError), new_run(tmp_path, 1):
        pass
    assert {path.name for path in runs.iterdir()} == there


async def test_a_damaged_file_of_the_record_is_named(world):
    @step
    async def pipeline(ws):
        raise RuntimeError("a bug")

    await world.run_one(pipeline)
    events = world.out / "item/events.jsonl"
    events.write_bytes(events.read_bytes()[4:])
    with pytest.raises(MinicombError, match=r"events.jsonl.* line 1, is damaged"):
        await world.run_one(pipeline)


async def test_a_full_disk_is_no_reason_to_delete_the_history(world, monkeypatch):
    def is_full(**_):
        raise OSError(errno.ENOSPC, "No space left on device")

    @step
    async def pipeline(ws):
        pass

    monkeypatch.setattr("minicomb.engine.run.item.History", is_full)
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


async def test_nothing_starts_on_the_workspace_of_a_step_that_has_ended(world):
    world.agent("writer", lambda reply: reply.write("page.md", "Birds."))
    kept = []

    @step
    async def draft(ws):
        kept.append(ws)

    @step
    async def pipeline(ws):
        await draft(ws)
        with pytest.raises(MinicombError, match="has ended"):
            await kept[0].write("notes.md", "Late.")
        with pytest.raises(MinicombError, match="has ended"):
            await Agent("writer").work(kept[0], "Write page.md.", writes="page.md")

    item = await world.run_one(pipeline)
    assert item.status == "done", item.reason
    assert world.replies("writer") == [], "nobody would see what it did"


async def test_a_rejected_item_has_the_files_of_its_pipeline_also_when_the_run_was_killed_at_its_end(world):
    @step
    async def pipeline(ws):
        await ws.write("page.md", "Herons wade.")
        raise Reject("no photo of a heron")

    assert (await world.run_one(pipeline)).files == {"page.md": "Herons wade."}

    events = world.out / "item/events.jsonl"  # As if it was killed before it wrote the last ones.
    events.write_text("".join(line for line in events.open() if '"item_ended"' not in line))
    item = await world.run_one(pipeline)

    assert (item.reason, item.files) == ("no photo of a heron", {"page.md": "Herons wade."})


OTHERS = {
    "copy": lambda ws, other: ws.copy("page.md", of=other.version),
    "reading": lambda ws, other: Agent("writer").work(ws, "Write.", reading={"other": other.version}),
    "work": lambda ws, other: Agent("writer").work(other, "Write."),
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


@step
async def last_page(ws, versions):
    return await versions[-1].read("page.md")


async def of_two_versions(ws, number):
    first, last = ws.fork(), ws.fork()
    await first.write("page.md", "heron")
    await last.write("page.md", ["owl", "kestrel"][number - 1])
    return await last_page(ws, [first.version, last.version])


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
        (of_two_versions, "kestrel"),
    ],
    ids=[
        "any arguments",
        "of one line",
        "a closure",
        "a default",
        "a closure in a check",
        "a default of a check",
        "the files of one of two versions",
    ],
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


@pytest.mark.parametrize("use", [appends, appends_and_rejects])
async def test_a_call_that_changes_its_arguments_does_so_again_or_is_refused(world, use):
    found = []

    @step
    async def pipeline(ws):
        seen = []
        with contextlib.suppress(Reject):
            await use(ws, seen)
        found.append(seen)
        if len(found) == 1:
            raise RuntimeError("a bug")

    first = await world.run_one(pipeline)
    await world.run_one(pipeline)
    assert "a bug" not in first.reason or found[0] == found[1], (first, found)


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
    assert Record(world.out).state().items["a"].status == "paused"
    assert cleaned == [True], "it is not cancelled a second time"
