"""The machine of an item and its saves: what a run says and does when one is left, gone or somewhere else."""

import asyncio
import errno
import json
import time
from contextlib import suppress
from unittest.mock import AsyncMock

import pytest

from minicomb import Agent, step
from minicomb.cli import main
from minicomb.cli.doubts import doubts_about_saves
from minicomb.engine import item, layers
from minicomb.engine.home import History
from minicomb.engine.inputs import Entry
from minicomb.engine.record import RecordWriter, open_record
from minicomb.engine.runner import check_run
from minicomb.errors import MinicombError, SettingsError, TransientError
from minicomb.protocols import ReplyEvent
from tests.support import fakes
from tests.support.this_machine import OneFolder, ThisMachine, WorldMachines
from tests.support.world import add_event, only_layers

pytestmark = only_layers


@pytest.fixture
def world(world, request):
    """A world in which each item keeps its files on a machine."""
    world.history = request.param
    return world


@step
async def two_pages(ws):
    for name in ("one.md", "two.md"):
        await Agent("writer").work(ws, f"Write {name}.")
    if not fakes.current.state.items:
        raise ValueError("a bug in the first run")


def writer(reply):
    reply.write(reply.message.split()[1].rstrip("."), "Rain.")


def change_save(world, **change):
    save = open_record(world.out).item("item").kept.save
    about = {"save": save.id, "settings": save.settings, "until": save.until, **save.machine._asdict(), **change}
    add_event(world.out, "machine_saved", **about)


async def test_when_the_last_save_has_expired_the_run_says_first_what_that_costs(world):
    world.agent("writer", writer)
    await world.run_one(two_pages)
    assert doubts_about_saves(world.settings, open_record(world.out).state().items) == []

    change_save(world, save="gone", until=time.time() - 1)
    [doubt] = doubts_about_saves(world.settings, open_record(world.out).state().items)
    assert "kept the files of item for 30 days" in doubt and "4 finished calls and replies" in doubt

    item = await world.run_one(two_pages)
    assert item.status == "done", item.reason
    assert len(world.replies("writer")) == 4
    [gone] = [event for event in open_record(world.out).events() if event.kind == "calls_gone"]
    assert gone.data["count"] == 4


async def test_the_files_of_an_item_at_another_provider_are_not_given_up_silently(world, monkeypatch):
    world.agent("writer", writer)
    await world.run_one(two_pages)
    change_save(world, use="elsewhere", options={"volume": True})

    with pytest.raises(SettingsError, match=r'elsewhere has .* item.*with `use = "elsewhere"` and `volume = true`'):
        await world.run_one(two_pages)
    monkeypatch.setattr(ThisMachine, "saves", False)
    change_save(world, use="tests.support.this_machine:WorldMachines")
    with pytest.raises(SettingsError, match="WorldMachines has the files of item"):
        await world.run_one(two_pages)
    assert len(world.replies("writer")) == 2


async def test_the_next_run_stops_what_a_killed_one_left_and_names_what_it_cannot_stop(world, monkeypatch, capsys):
    world.agent("writer", writer)
    await world.run_one(two_pages)
    use = "tests.support.this_machine:WorldMachines"
    for name in ("left", "stuck"):
        add_event(world.out, "machine_runs", id=name, use=use, options={})
    stopped = []

    async def stop(self, id):
        if id == "stuck":
            raise TransientError("the service does not answer")
        await asyncio.sleep(0.1)
        stopped.append(id)

    monkeypatch.setattr(WorldMachines, "stop", stop)
    item = await world.run_one(two_pages)

    assert item.status == "done", item.reason
    assert stopped == ["left"]
    machines = [event for event in open_record(world.out).events() if event.kind in ("machine_runs", "machine_stopped")]
    started = [event.data["id"] for event in machines if event.kind == "machine_runs"]
    assert len(started) == 1 + 2 + 1, "F9: with the same settings, the machine from the save is the only one"
    [ended] = [n for n, event in enumerate(machines) if (event.kind, event.data["id"]) == ("machine_stopped", "left")]
    assert machines[ended + 1].data["id"] == started[-1], "it may need what the one before had"
    assert open_record(world.out).state().machines.keys() == {"item"}
    assert main(["show", str(world.out), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["sandboxes_left"] == {"item": {"stuck": use}}
    assert main(["show", str(world.out)]) == 0
    assert "may still run: stuck" in " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize("how", ["never answers", "is cancelled"])
async def test_a_machine_that_does_not_stop_keeps_no_other_item_waiting(world, monkeypatch, how):
    world.limits["at_once"] = 1
    ended = []

    @step
    async def pipeline(ws):
        ended.append(await ws.read("id"))
        if len(ended) <= 2:
            raise ValueError("a bug in the first run")

    items = {id: {"id": id} for id in ("item", "other")}
    await world.run(pipeline, items)
    add_event(world.out, "machine_runs", id="left", use="tests.support.this_machine:WorldMachines", options={})

    async def stop(self, id):
        if how == "is cancelled":
            raise asyncio.CancelledError
        await asyncio.sleep(60)

    monkeypatch.setattr(WorldMachines, "stop", stop)
    monkeypatch.setattr(item, "_STOP_LIMIT_S", 0.5)
    assert [item.status for item in (await world.run(pipeline, items)).values()] == ["done", "done"]
    assert open_record(world.out).state().machines.keys() == {"item"}, "nobody knows whether it still runs"
    if how == "never answers":
        assert ended[2:] == ["other", "item"]


async def test_a_provider_of_someones_own_that_lacks_something_is_refused(world, monkeypatch):
    monkeypatch.delattr(ThisMachine, "forget")
    given = Entry(folder=world.folder)  # After another test, `two_pages` wants one.
    with pytest.raises(SettingsError, match=r"WorldMachines has no `forget`; docs/sandboxes/custom\.md"):
        await check_run(two_pages, [given], world.settings)


async def test_the_page_names_files_that_a_step_changed_and_did_not_hand_on(world, capsys):
    @step(writes="page.md")
    async def rewrite(ws):
        await Agent("writer").work(ws, "Write page.md.")

    @step
    async def pipeline(ws):
        await rewrite(ws)
        await Agent("tidy").work(ws, "Tidy up.", writes="page.md")
        return await ws.read("notes.md")

    def writer(reply):
        reply.write("page.md", "Rain.")
        reply.write("notes.md", "Changed for myself.")

    world.agent("writer", writer)
    world.agent("tidy", lambda reply: reply.write("notes.md", "Tidied."))
    item = await world.run_one(pipeline, {"notes.md": "Mine."})

    assert item.value == "Mine.", item.reason
    assert main(["show", str(world.out), "item", "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["put_back"] == {"pipeline/rewrite": {"count": 1, "first": ["notes.md"]}}
    number = shown["history"][-1]["number"]
    assert main(["show", str(world.out), "item", str(number), "--json"]) == 0
    [reply] = json.loads(capsys.readouterr().out)["replies"]
    assert reply["files"]["put_back"] == {"count": 1, "first": ["notes.md"]}


async def test_an_item_is_done_when_its_files_are_here_whatever_becomes_of_its_last_save(world):
    """F8."""
    world.may_save.clear()
    world.agent("writer", lambda reply: reply.write("page.md", "Rain."))

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.")

    def lose(event):
        if event.kind == "item_ended":
            world.lose_machines()

    item = await world.run_one(pipeline, on_event=lose)

    assert (item.status, item.files) == ("done", {"page.md": "Rain."})
    kinds = [event.kind for event in open_record(world.out).events()]
    assert "machine_saved" not in kinds and "machine_lost" not in kinds


@pytest.mark.parametrize("is_stopped", [False, True], ids=["at its end", "stopped"])
@pytest.mark.parametrize("fault", ["refused", "too slow", "lost"])
async def test_a_save_that_fails_is_told_on_both_pages(world, monkeypatch, capsys, fault, is_stopped):
    """F2. After a loss or Ctrl-C, what came since the save before is paid for again."""
    settle = layers.Layers._settle

    async def lose_and_settle(self):
        world.lose_machines()
        world.may_save.set()
        await settle(self)

    match fault:
        case "refused":
            why = "no room for another save"
            monkeypatch.setattr(OneFolder, "save", AsyncMock(side_effect=MinicombError(why)))
        case "too slow":
            why = "the last save took longer than 0.5 s"
            monkeypatch.setattr(layers, "LAST_SAVE_LIMIT_S", 0.5)
            world.may_save.clear()
        case "lost":
            why = "this sandbox has ended"
            world.may_save.clear()
            monkeypatch.setattr(layers.Layers, "_settle", lose_and_settle)
    world.agent("writer", writer)

    if is_stopped:
        await world.interrupt(two_pages, {"item": {}}, agent="writer", reply=2)
    else:
        await world.run_one(two_pages)

    told = [event.data["error"] for event in open_record(world.out).events() if event.kind == "save_failed"]
    assert {*told} == {why}
    assert main(["show", str(world.out)]) == 0
    assert "1 item not saved" in capsys.readouterr().out
    assert main(["show", str(world.out), "item"]) == 0
    assert f"what it did since the one before: {why}" in " ".join(capsys.readouterr().out.split())


async def test_an_item_goes_on_after_the_disk_was_too_full_to_tell_that_a_save_failed(world, monkeypatch):
    add, refused = RecordWriter.add, []

    def add_if_it_fits(self, event):
        if event.kind in ("save_failed", "machine_lost") and len(refused) < 2:
            refused.append(event.kind)
            raise OSError(errno.ENOSPC, "No space left on device")
        add(self, event)

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write one.md.")
        while len(refused) < 2:
            await asyncio.sleep(0.01)

    monkeypatch.setattr(RecordWriter, "add", add_if_it_fits)
    monkeypatch.setattr(OneFolder, "save", AsyncMock(side_effect=MinicombError("no room for another save")))
    world.agent("writer", writer)

    async with asyncio.timeout(60):
        item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    assert refused == ["save_failed", "machine_lost"]


async def test_an_item_that_loses_its_machine_on_the_way_home_still_has_its_limit(world, monkeypatch):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.")

    loop, passed = asyncio.get_running_loop(), 0
    clock = loop.time

    def let_time_pass():
        """More than half of what the item has, so that it runs out in its second start, and only if that has no time
        of its own."""
        nonlocal passed
        passed += 600

    async def slow_the_second_time(reply):
        if len(world.replies("writer")) == 2:
            let_time_pass()
            await asyncio.sleep(5)
        writer(reply)

    async def lose_and_fetch(*given):
        let_time_pass()
        world.lose_machines()
        await fetch(*given)

    fetch = History._fetch
    monkeypatch.setattr(loop, "time", lambda: clock() + passed)
    monkeypatch.setattr(History, "_fetch", lose_and_fetch)
    world.may_save.clear()
    world.limits["item_timeout_s"] = 1000
    world.agent("writer", slow_the_second_time)
    ended = await world.run_one(pipeline)

    assert (ended.status, ended.reason) == ("failed", "it took longer than 1000 s")
    assert len(world.replies("writer")) == 2


@pytest.mark.parametrize("pause_s", [0, 0.5], ids=["while its history closes", "later"])
async def test_a_run_that_is_stopped_while_a_lost_item_cleans_up_starts_no_new_machine(world, pause_s):
    cleaning, cleaned = asyncio.Event(), asyncio.Event()

    @step
    async def pipeline(ws):
        await ws.run("true")
        world.lose_machines()
        try:
            with suppress(MinicombError):
                await ws.run("true")
            await asyncio.sleep(60)
        finally:
            await asyncio.sleep(pause_s)
            cleaning.set()
            await asyncio.sleep(0.5)
            cleaned.set()

    run = await world.start(pipeline, {"item": {}}, until=cleaning)
    run.cancel()
    await asyncio.wait([run])

    assert run.cancelled()
    assert cleaned.is_set()
    assert [event.kind for event in open_record(world.out).events()].count("item_started") == 1
    assert len(world.sandboxes) == 1


class LongReply:
    """A harness whose program goes on writing in its first reply, and tells in the next one what it finds."""

    install = "true"
    session = None
    run = """
        cat > /dev/null
        if [[ -e $MEMORY/began ]]; then cat page.md; exit; fi
        touch $MEMORY/began
        for number in {1..600}; do echo $number > page.md; sleep 0.1; done
    """

    async def read(self, output):
        yield ReplyEvent("done", "".join([line async for line in output]))


@step
async def one_long_reply(ws):
    return await Agent("writer").session(ws).say("Write page.md.")


async def saved_page(world, after=0):
    """Wait for a save with a later version of the page, and return its number."""
    while True:
        await asyncio.sleep(0.02)
        with suppress(MinicombError):  # There is no record yet.
            kept = open_record(world.out).item("item").kept.save
            views = world.folder / "machines" / "saves" / (kept.id if kept else "none") / "views"
            for page in views.glob("*/workspace/up/page.md"):
                if (number := int(page.read_text() or 0)) > after:
                    return number


async def test_a_long_reply_is_saved_again_and_again_while_it_goes_on(world, monkeypatch):
    monkeypatch.setattr(layers, "WORKING_SAVE_S", 0.5)
    world.agent("writer", harness=f"{__name__}:LongReply")

    async def lose_later():
        second = await saved_page(world, after=await saved_page(world))
        world.lose_machines()
        return second

    losing = asyncio.create_task(lose_later())
    item = await world.run_one(one_long_reply)

    assert int(item.value) >= await losing, item.reason


async def test_a_stop_says_when_the_end_of_a_long_reply_is_in_no_save(world, monkeypatch):
    """F2. All commits are in the save before, but not what the agent did since."""
    monkeypatch.setattr(layers, "WORKING_SAVE_S", 0.5)
    monkeypatch.setattr(layers, "LAST_SAVE_LIMIT_S", 0.5)
    world.agent("writer", harness=f"{__name__}:LongReply")
    is_saved = asyncio.Event()

    async def hold_later():
        await saved_page(world)
        world.may_save.clear()
        is_saved.set()

    holding = asyncio.create_task(hold_later())
    run = await world.start(one_long_reply, {"item": {}}, until=is_saved)
    run.cancel()
    await asyncio.wait([run, holding])

    told = [event.data["error"] for event in open_record(world.out).events() if event.kind == "save_failed"]
    assert told == ["the last save took longer than 0.5 s"]


async def test_a_save_that_was_asked_for_while_one_failed_is_made(world, monkeypatch):
    began, asked, save = asyncio.Event(), asyncio.Event(), OneFolder.save

    async def fail_first(*given):
        if not began.is_set():
            began.set()
            await asked.wait()
            raise MinicombError("no room for another save")
        return await save(*given)

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write one.md.")
        await began.wait()
        await Agent("writer").work(ws, "Write two.md.")
        asked.set()
        async with asyncio.timeout(10):
            while not open_record(world.out).item("item").kept.save:
                await asyncio.sleep(0.02)

    monkeypatch.setattr(OneFolder, "save", fail_first)
    world.agent("writer", writer)
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
