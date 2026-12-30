"""The machine of an item and its saves: what a run says and does when one is left, gone or somewhere else."""

import json
import time

import pytest

from minicomb import Agent, step
from minicomb.cli import main
from minicomb.cli.doubts import doubts_about_saves
from minicomb.engine.record import open_record
from minicomb.engine.runner import check_run
from minicomb.errors import SettingsError, TransientError
from tests.support import fakes
from tests.support.machine import history_for


@pytest.fixture
def world(world, monkeypatch):
    """A world in which each item keeps its files on a machine."""
    world.history = "machine"
    monkeypatch.setattr("minicomb.engine.item.history_for", history_for)
    return world


@step
async def two_pages(ws):
    for name in ("one.md", "two.md"):
        await Agent("writer").work(ws, f"Write {name}.")
    if not fakes.current.state.items:
        raise ValueError("a bug in the first run")


def writer(turn):
    turn.write(turn.message.split()[1].rstrip("."), "Rain.")


def change_save(world, **change):
    path = world.out / "items/item/machine.json"
    told = json.loads(path.read_text())
    told["save"] |= change
    path.write_text(json.dumps(told))


async def test_when_the_last_save_has_expired_the_run_says_first_what_that_costs(world, monkeypatch):
    world.agent("writer", writer)
    await world.run_one(two_pages)
    monkeypatch.setattr(fakes.FakeSandboxProvider, "mounts", True)
    monkeypatch.setattr(fakes.FakeSandboxProvider, "saves", True)
    assert doubts_about_saves(world.settings, world.out, ["item"]) == []

    change_save(world, id="gone", until=time.time() - 1)
    [doubt] = doubts_about_saves(world.settings, world.out, ["item"])
    assert "kept the files of item for 30 days" in doubt and "4 finished calls and turns" in doubt

    monkeypatch.undo()
    monkeypatch.setattr("minicomb.engine.item.history_for", history_for)
    monkeypatch.setenv("MINICOMB_TEST_KEY", "sk-fake-0123456789abcdef")
    for path in (world.folder / "saves").iterdir():
        path.write_text("[]")
    item = await world.run_one(two_pages)
    assert item.status == "done", item.reason
    assert len(world.turns("writer")) == 4
    [gone] = [event for event in open_record(world.out).events() if event.kind == "calls_gone"]
    assert gone.data["count"] == 4


async def test_the_files_of_an_item_at_another_provider_are_not_given_up_silently(world):
    world.agent("writer", writer)
    await world.run_one(two_pages)
    change_save(world, machine={"use": "elsewhere", "options": {}})

    with pytest.raises(SettingsError, match=r'elsewhere has the files of item.*go on with `use = "elsewhere"`'):
        await world.run_one(two_pages)
    assert len(world.turns("writer")) == 2


async def test_the_next_run_stops_what_a_killed_one_left_and_names_what_it_cannot_stop(world, monkeypatch, capsys):
    world.agent("writer", writer)
    await world.run_one(two_pages)
    path = world.out / "items/item/machine.json"
    told = json.loads(path.read_text())
    use = "tests.support.fakes:FakeSandboxProvider"
    told["machines"] = {name: {"use": use, "options": {}} for name in ("left", "stuck")}
    path.write_text(json.dumps(told))
    stopped = []

    async def stop(self, id):
        if id == "stuck":
            raise TransientError("the service does not answer")
        stopped.append(id)

    monkeypatch.setattr(fakes.FakeSandboxProvider, "stop", stop)
    item = await world.run_one(two_pages)

    assert item.status == "done", item.reason
    assert stopped == ["left"]
    assert open_record(world.out).machines().keys() == {"item"}
    assert main(["show", str(world.out), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["sandboxes_left"] == [{"item": "item", "id": "stuck", "use": use}]
    assert main(["show", str(world.out)]) == 0
    assert "may still run: stuck" in " ".join(capsys.readouterr().out.split())


async def test_the_events_say_when_a_machine_starts_and_when_it_is_saved(world):
    world.agent("writer", writer)
    world.sandbox_errors.append(TransientError("no machine is free"))
    await world.run_one(two_pages)

    told = [event for event in open_record(world.out).events() if event.kind.startswith("machine_")]
    starts = [(event.kind, event.data) for event in told if event.kind != "machine_saved"]
    assert starts == [("machine_starting", {"save": None}), ("machine_started", {"error": None})] * 2
    assert {"save", "seconds"} == {key for event in told if event.kind == "machine_saved" for key in event.data}
    state = open_record(world.out).state().items["item"]
    assert (state.starting, state.from_save) == (0, False)


async def test_the_events_say_why_a_machine_did_not_start(world):
    world.agent("writer", writer)
    world.limits["retries"] = 0
    world.sandbox_errors.append(TransientError("no machine is free"))
    item = await world.run_one(two_pages)

    assert item.status == "failed"
    [error] = [event.data["error"] for event in open_record(world.out).events() if event.kind == "machine_started"]
    assert "no machine is free" in error


async def test_a_provider_of_someones_own_that_lacks_something_is_refused(world, monkeypatch):
    monkeypatch.delattr(fakes.FakeSandboxProvider, "forget")
    with pytest.raises(SettingsError, match=r"FakeSandboxProvider has no `forget`; docs/sandboxes/custom\.md"):
        await check_run(two_pages, None, world.settings)


async def test_the_page_names_files_that_a_step_changed_and_did_not_hand_on(world, capsys):
    @step(writes="page.md")
    async def rewrite(ws):
        await Agent("writer").work(ws, "Write page.md.")

    @step
    async def pipeline(ws):
        await rewrite(ws)
        await Agent("tidy").work(ws, "Tidy up.", writes="page.md")
        return await ws.read("notes.md")

    def writer(turn):
        turn.write("page.md", "Rain.")
        turn.write("notes.md", "Changed for myself.")

    world.agent("writer", writer)
    world.agent("tidy", lambda turn: turn.write("notes.md", "Tidied."))
    item = await world.run_one(pipeline, {"notes.md": "Mine."})

    assert item.value == "Mine.", item.reason
    assert main(["show", str(world.out), "item", "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["put_back"] == [{"step": "pipeline/rewrite", "count": 1, "first": ["notes.md"]}]
    number = shown["history"][-1]["number"]
    assert main(["show", str(world.out), "item", str(number), "--json"]) == 0
    [turn] = json.loads(capsys.readouterr().out)["turns"]
    assert turn["files"]["put_back"] == {"count": 1, "first": ["notes.md"]}
