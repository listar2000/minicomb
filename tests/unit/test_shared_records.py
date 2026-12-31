"""A record into which several commands write, or that a killed one left: who may touch an item, and how it is read."""

import asyncio
import json
import time

import pytest

from minicomb import step
from minicomb.engine.events import RunState
from minicomb.engine.record import Command, ItemWriter, Record, RecordWriter, open_record
from minicomb.engine.secrets import Secrets
from tests.support.fakes import FakeSandboxProvider
from tests.support.world import add_event, queued


@step
async def pipeline(ws):
    await ws.write("page.md", "Rain.")


@pytest.mark.parametrize("redo", [False, True])
async def test_a_command_stops_a_machine_that_an_ended_item_left_before_it_starts_the_item(world, monkeypatch, redo):
    happened = []

    @step
    async def pipeline(ws):
        happened.append("started")

    async def stop(self, id):
        await asyncio.sleep(0.05)
        happened.append(f"stopped {id}")

    before = await world.run_one(pipeline)
    add_event(world.out, "machine_runs", id="left", use="tests.support.fakes:FakeSandboxProvider", options={})
    monkeypatch.setattr(FakeSandboxProvider, "stop", stop)
    assert await world.run_one(pipeline, redo=["pipeline"] if redo else []) == before
    assert open_record(world.out).state().machines == {}
    assert happened == ["started", "stopped left", *(["started"] if redo else [])]


@pytest.mark.parametrize("when", ["item_queued", "items_chosen"])
async def test_an_item_that_another_command_takes_meanwhile_is_left_alone(world, when):
    other = RecordWriter(world.out, Secrets([]), RunState(), "pipeline", world.settings, None)

    def take(event):
        if event.kind == when and event.item in (None, "a"):
            assert other.item("b").take()

    assert (await world.run(pipeline, {"a": {}, "b": {}}, on_event=take)).keys() == {"a"}
    assert world.state.items.keys() == {"a"}
    assert "item_started" not in [event.kind for event in open_record(world.out).events("b")]


async def killed_before_its_end(world):
    path = world.out / "items/item/events.jsonl"
    path.write_text("".join(line for line in path.open() if '"item_ended"' not in line))


async def killed_after_it_was_asked_for_again(world):
    add_event(world.out, "item_queued", **queued("item", pipeline="pipeline")[0].data)


async def without_its_outcome(world):
    path = world.out / "items/item/item.json"
    path.write_text(json.dumps({name: told for name, told in json.loads(path.read_text()).items() if name in ASKED}))


async def cancelled_while_its_end_is_written(world):
    run, loop, end = asyncio.current_task(), asyncio.get_running_loop(), ItemWriter.end

    def end_and_stop(self, *arguments):
        loop.call_soon_threadsafe(run.cancel)
        time.sleep(0.05)
        return end(self, *arguments)

    with pytest.MonkeyPatch.context() as patch, pytest.raises(asyncio.CancelledError):
        patch.setattr(ItemWriter, "end", end_and_stop)
        await world.run(pipeline, ITEMS, only=["item"], redo=["pipeline"])
    run.uncancel()


ASKED = ("format", "version", "pipeline", "command", "settings")
ITEMS = {"item": {}, "other": {}}


@pytest.mark.parametrize(
    ("break_off", "ended"),
    [
        (killed_before_its_end, False),
        (killed_after_it_was_asked_for_again, False),
        (without_its_outcome, True),
        (cancelled_while_its_end_is_written, True),
    ],
)
async def test_after_any_interruption_the_files_of_an_item_say_what_its_events_do(world, break_off, ended):
    command = Command("/somewhere", ("run", "guide.py:pipeline"))
    [before] = (await world.run(pipeline, ITEMS, only=["item"], command=command)).values()
    await break_off(world)
    outcomes = await world.run(pipeline, ITEMS, only=["other"])

    assert outcomes.get("item") == (before if ended else None)
    record = open_record(world.out)
    assert record.state().items["item"].status == ("done" if ended else "waiting")
    assert ("output" in record.folders("item")) == ended
    if break_off is not cancelled_while_its_end_is_written:
        assert record.command("item") == command, "that the other item ran changes nothing about this one"


def test_whoever_follows_several_items_gets_each_event_once_and_those_of_an_item_in_their_order(tmp_path):
    reader = Record(tmp_path).follow()

    def write(id: str, *events: tuple[str, float], rest: str = "") -> None:
        path = tmp_path / "items" / id / "events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as file:
            file.writelines(json.dumps({"kind": kind, "at": at, "item": id}) + "\n" for kind, at in events)
            file.write(rest)

    def new() -> list[tuple[str | None, str, float]]:
        return [(event.item, event.kind, event.at) for event in reader.look()]

    write("a", ("step_started", 5), ("step_ended", 3))  # The clock was set back.
    write("b", ("step_started", 4))
    assert new() == [("b", "step_started", 4), ("a", "step_started", 5), ("a", "step_ended", 3)]
    write("b", ("step_ended", 6), rest='{"kind": "text", ')
    write("a", ("text", 1))  # It is older than what was read already.
    assert new() == [("a", "text", 1), ("b", "step_ended", 6)]
    write("b", rest='"at": 7, "item": "b"}\n')
    assert new() == [("b", "text", 7)]
    assert new() == []


@pytest.mark.parametrize("clock", [0, -100])
async def test_an_item_whose_process_died_ends_once_and_with_what_happened_last_in_it(world, clock):
    await world.run_one(pipeline)
    path = world.out / "items/item/events.jsonl"
    *lines, last = map(json.loads, path.read_text().splitlines()[:4])
    latest = last["at"] if clock == 0 else lines[-1]["at"]  # So it never ends before something in it began.
    last["at"] += clock
    path.write_text("\n".join([*map(json.dumps, [*lines, last]), '{"kind": "te']))
    reader = open_record(world.out).follow()

    died = reader.look()[-1]
    assert (died.kind, died.data, died.at) == ("item_stopped", {"how": "died"}, latest)
    assert reader.look() == []

    await world.run_one(pipeline)
    assert [event.kind for event in reader.look()][:2] == ["item_queued", "item_started"]
    assert open_record(world.out).events().count(died) == 1
    told = json.loads((world.out / "items/item/item.json").read_text())
    assert told["ran"][0]["to"] == round(died.at, 6)
