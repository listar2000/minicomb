"""A record into which several commands write, or that a killed one left: who may touch an item, and how it is read."""

import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace

import pytest

from minicomb import engine, step
from minicomb.cli import main
from minicomb.cli.commands import _read
from minicomb.cli.output import describe_pause
from minicomb.engine import runner
from minicomb.engine.events import Event, RunState, fold
from minicomb.engine.record import FORMAT, Command, ItemWriter, Record, RecordWriter, _Place, new_run
from minicomb.engine.runner import How, resume
from minicomb.engine.secrets import Secrets
from minicomb.errors import SettingsError, TransientError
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
        if happened.count(f"stopped {id}") == 1:
            raise TransientError("503 for https://machines.example.com/stop?key=0123456789")

    before = await world.run_one(pipeline)
    add_event(world.out, "machine_runs", id="left", use="tests.support.fakes:FakeSandboxProvider", options={})
    monkeypatch.setattr(FakeSandboxProvider, "stop", stop)
    assert await world.run_one(pipeline, redo=["pipeline"] if redo else []) == before
    assert Record(world.out).state().machines == {}
    assert happened == ["started", "stopped left", "stopped left", *(["started"] if redo else [])]
    told = (world.out / "item/events.jsonl").read_text()
    assert "retry_started" in told and "0123456789" not in told, "a command need not know the keys of the item"


@pytest.mark.parametrize("when", ["item_queued", "items_chosen"])
async def test_an_item_that_another_command_takes_meanwhile_is_left_alone(world, when):
    other = RecordWriter(world.out, Secrets([]), RunState())

    def take(event):
        if event.kind == when and event.item in (None, "a"):
            assert other.item("b").take()
            other.add(*queued("b", at=time.time(), pipeline="pipeline", by=other.id))

    assert (await world.run(pipeline, {"a": {}, "b": {}}, on_event=take)).keys() == {"a"}
    assert world.state.items.keys() == {"a"}
    assert "item_started" not in [event.kind for event in Record(world.out).events("b")]


async def test_the_old_machine_of_an_item_stops_although_somebody_copies_its_files(world):
    await world.run_one(pipeline)
    add_event(world.out, "machine_runs", id="left", use="tests.support.fakes:FakeSandboxProvider", options={})
    with Record(world.out).held("item") as is_held:
        assert is_held
        going_on = asyncio.create_task(world.run_one(pipeline))
        await asyncio.sleep(0.5)
    await going_on
    assert Record(world.out).state().machines == {}


@pytest.mark.parametrize("left", [True, False])
async def test_an_item_runs_although_another_command_stops_its_old_machine_or_looks_what_to_repair(world, left):
    items = {"item": {}, "other": {}}
    before = await world.run(pipeline, items)
    if left:
        add_event(world.out, "machine_runs", id="left", use="tests.support.fakes:FakeSandboxProvider", options={})
    other = RecordWriter(world.out, Secrets([]), RunState())

    def take(event):
        if event.kind == "items_chosen" and other.item("item").take():
            asyncio.get_running_loop().call_later(0.3, other.close)

    assert await world.run(pipeline, items, redo=["pipeline"], on_event=take) == before


@pytest.mark.parametrize("in_line", [True, False])
async def test_what_another_command_did_since_the_plan_was_made_is_not_paid_again(world, monkeypatch, in_line):
    ran, busy, go_on, check = [], asyncio.Event(), asyncio.Event(), runner.check_settings
    world.limits["at_once"] = 1

    @step
    async def pipeline(ws):
        ran.append(await ws.read("id"))
        if ran == ["a", "b", "a"]:
            busy.set()
            await go_on.wait()

    def redo(item=None):
        hows = dict.fromkeys("ab", How(pipeline, world.settings))
        return asyncio.create_task(resume(world.out, hows, item, redo=["pipeline"]))

    async def check_while_another_runs(plugins, may_start):
        monkeypatch.setattr(runner, "check_settings", check)
        go_on.set()
        await (other if in_line else redo("b"))

    await world.run(pipeline, {id: {"id": id} for id in ("a", "b")})
    if in_line:
        other = redo()  # It has `b` in line when the plan is made.
        await busy.wait()
    monkeypatch.setattr(runner, "check_settings", check_while_another_runs)
    with pytest.raises(SettingsError, match="b: in use by another command"):
        await redo("b")
    assert ran == (["a", "b", "a", "b"] if in_line else ["a", "b", "b"])


@pytest.mark.parametrize("since", ["it was done", "it was running"])
async def test_what_another_command_did_since_someone_looked_is_neither_paid_again_nor_undone(world, since):
    ran = []

    @step
    async def pipeline(ws, tone="old"):
        ran.append(tone)

    def redo(tone, **options):
        how = How(pipeline, replace(world.settings, pipeline={"tone": tone}))
        return resume(world.out, {"item": how}, redo=["pipeline"], **options)

    await world.run_one(pipeline)
    seen = []

    def look(event):
        if event.kind == "step_started":
            seen.append(Record(world.out).state())

    if since == "it was done":
        seen.append(Record(world.out).state())
    await redo("new", on_event=look)
    with pytest.raises(SettingsError, match="in use by another command"):
        await redo("old", seen=seen[0])
    assert ran == ["old", "new"]
    assert json.loads((world.out / "item/item.json").read_text())["settings"]["pipeline"] == {"tone": "new"}


async def test_an_item_that_someone_keeps_locked_does_not_hold_up_the_others(world, monkeypatch):
    other = RecordWriter(world.out, Secrets([]), RunState())
    monkeypatch.setattr(runner, "_BUSY_LIMIT_S", 0.2)

    def take(event):
        if event.kind == "items_chosen":
            assert other.item("a").take()

    world.limits["at_once"] = 1
    await world.run(pipeline, {"a": {}, "b": {}}, on_event=take)
    assert {id: item.status for id, item in world.state.items.items()} == {"a": "waiting", "b": "done"}
    assert world.state.plan.in_use == [], "nobody else runs it, so this command has not done all"


def test_only_what_a_killed_command_left_is_removed(tmp_path):
    names = [f".running-{'a' * 32}", f".running-{'b' * 32}", ".running-my-job"]
    for name, text in zip(names, ["", "mine", "mine"], strict=True):
        (tmp_path / name).write_text(text)
    going = RecordWriter(tmp_path, Secrets([]), RunState())
    going.begin()
    assert Record(tmp_path).commands(tidy=True) == {going.id}
    assert {path.name for path in tmp_path.iterdir()} == {*names[1:], f".running-{going.id}"}


async def test_an_item_goes_on_when_a_new_command_takes_it_during_a_look(world, monkeypatch):
    await world.run_one(pipeline)
    reader, other = Record(world.out).follow("item"), RecordWriter(world.out, Secrets([]), RunState())
    look = _Place.read

    def take_first(*arguments, **named):
        other.begin()
        add_event(world.out, "item_queued", **queued("item", pipeline="pipeline", by=other.id)[0].data)
        named["end"] = (world.out / "item/events.jsonl").stat().st_size
        return look(*arguments, **named)

    with monkeypatch.context() as patch:
        patch.setattr(_Place, "read", take_first)
        state = fold(reader.look())
    assert reader.goes_on(state)
    other.close()
    reader.look()
    assert not reader.goes_on(state)


@pytest.mark.parametrize("when", ["item_queued", "items_chosen"])
async def test_an_item_that_is_paused_before_its_turn_does_not_start(world, when):
    """Also when that happens before the run has got to it at all."""
    other = RecordWriter(world.out, Secrets([]), RunState())

    def pause_b(event):
        if event.kind == when and event.item in (None, "a"):
            assert other.item("b").take()
            other.add(Event("item_stopped", time.time(), "b", data={"how": "paused"}))
            other.item("b").close()

    assert (await world.run(pipeline, {"a": {}, "b": {}}, on_event=pause_b)).keys() == {"a"}
    assert world.state.items["b"].status == "paused"
    assert "item_started" not in [event.kind for event in Record(world.out).events("b")]
    assert (await world.run(pipeline, None)).keys() == {"a", "b"}


async def test_a_pause_while_the_old_output_is_deleted_comes_before_the_start(world):
    """That takes seconds if there are many files, and the item cannot be taken meanwhile."""

    def ask(event):
        if event.kind == "item_queued":
            Record(world.out).ask_to_pause("item", event.data["by"])

    await world.run_one(pipeline)
    await world.run(pipeline, None, redo=["pipeline"], on_event=ask)
    assert world.state.items["item"].status == "paused"
    assert [event.kind for event in Record(world.out).events()].count("item_started") == 1


async def test_a_pause_while_resume_still_reads_the_settings_is_not_undone(world):
    """Also if the item was paused before."""
    items = {"a": {}, "b": {}}
    await world.run(pipeline, items)
    for id, kind, data in [("b", "item_queued", queued("b")[0].data), ("b", "item_stopped", {"how": "paused"})]:
        add_event(world.out, kind, id, **data)
    seen = Record(world.out).state()
    assert (await engine.pause.pause(world.out, "b")).items["b"].status == "paused"
    await world.run(pipeline, items, redo=["pipeline"], seen=seen)
    assert {id: item.status for id, item in world.state.items.items()} == {"a": "done", "b": "paused"}
    assert (world.state.plan.items, world.state.plan.in_use) == (["a", "b"], []), "it is not all done, nor another's"


def test_what_a_killed_command_left_is_paused_and_its_machines_stop(world, monkeypatch, capsys):
    async def stop(self, id):
        if id == "stuck":
            await asyncio.Event().wait()

    monkeypatch.setattr(FakeSandboxProvider, "stop", stop)
    monkeypatch.setattr(engine.pause, "LIMIT_S", 1)
    asyncio.run(world.run_one(pipeline))
    asyncio.run(killed_before_its_end(world))
    machine = {"use": "tests.support.fakes:FakeSandboxProvider", "options": {}}
    add_event(world.out, "machine_runs", id="left", **machine)
    assert main(["pause", "--records", str(world.records)]) == 0
    state = Record(world.out).state()
    assert (state.items["item"].status, state.machines) == ("paused", {})
    assert main(["show", "--all", "--records", str(world.records)]) == 0
    assert "‖ 1 paused" in capsys.readouterr().out

    add_event(world.out, "machine_runs", id="stuck", **machine)
    capsys.readouterr()
    assert main(["pause", "item", "--records", str(world.records)]) == 1
    told = capsys.readouterr()
    assert told.out.splitlines() == [
        "item is paused.",
        "The command that ran item had died, so it goes on from the last save before that.",
    ]
    note = " ".join(told.err.split())
    assert "may still run: stuck of item" in note
    assert f"`minicomb pause item --records {world.records}` stops them" in note


def runs(world, id, *, begun=True):
    """Another command that has just started an item, or is about to."""
    other = RecordWriter(world.out, Secrets([]), RunState())
    assert other.item(id).take()
    for each in (
        *queued(id, at=time.time(), by=other.id),
        *([Event("item_started", time.time(), id)] if begun else []),
    ):
        other.add(each)
    return other


def end(other):
    other.add(Event("save_failed", time.time(), "item", data={"error": "refused"}))
    other.add(Event("item_ended", time.time(), "item", data={"status": "done", "reason": None}))


def die(other):
    """Before the last save. Its lock is gone with it."""


def start_and_die(other):
    other.add(Event("item_started", time.time(), "item"))


def end_and_leave_it_to_the_next(other):
    other.add(Event("item_stopped", time.time(), "item", data={"how": "paused"}))
    [again] = queued("item", at=time.time(), by="the next one")
    other.add(again)


@pytest.mark.parametrize(
    ("meanwhile", "status", "told", "note"),
    [
        (end, "done", ["item ended before that: done."], "the last save of item failed"),
        (die, "paused", ["item is paused."], "the command that ran item died before the pause was complete"),
        (start_and_die, "paused", ["item is paused."], "the command that ran item died before the pause was complete"),
        (end_and_leave_it_to_the_next, "waiting", [], "another command has gone on with item"),
    ],
)
async def test_a_pause_tells_what_the_command_that_ran_the_item_did(world, meanwhile, status, told, note):
    await world.run_one(pipeline)
    other = runs(world, "item", begun=meanwhile is not start_and_die)

    def on_wait(count):
        meanwhile(other)
        other.close()

    paused = await engine.pause.pause(world.out, "item", on_wait)
    lines, notes = describe_pause(Record(world.out), paused)
    assert [line.plain for line in lines] == told
    assert len(notes) == 1 and note in notes[0]
    item = Record(world.out).item("item")
    assert (item.status, item.died) == (status, meanwhile in (die, start_and_die)), "and `show` still says that it died"


async def test_whoever_stops_waiting_for_a_pause_still_learns_what_became_of_the_items(world, monkeypatch):
    stopping, may_stop = asyncio.Event(), asyncio.Event()

    async def stop(self, id):
        stopping.set()
        await may_stop.wait()

    await world.run(pipeline, {"item": {}, "other": {}})
    await killed_before_its_end(world)
    add_event(world.out, "machine_runs", id="left", use="tests.support.fakes:FakeSandboxProvider", options={})
    monkeypatch.setattr(FakeSandboxProvider, "stop", stop)
    other = runs(world, "other")
    pausing = asyncio.create_task(engine.pause.pause(world.out))
    await stopping.wait()
    for _ in range(2):  # Ctrl-C, and once more.
        pausing.cancel()
        await asyncio.sleep(0.05)
    may_stop.set()
    paused = await pausing
    assert paused.items.keys() == {"item"} and not paused.items["item"].kept.machines
    assert paused.late == ["other"]
    assert other.item("other").is_to_pause(), "it is asked for all the same"


async def test_a_pause_that_takes_too_long_says_so_and_still_happens(world, monkeypatch):
    begun, may_end = asyncio.Event(), asyncio.Event()

    @step
    async def pipeline(ws):
        try:
            begun.set()
            await asyncio.sleep(60)
        finally:
            await may_end.wait()

    run = await world.start(pipeline, {"item": {}}, until=begun)
    monkeypatch.setattr(engine.pause, "LIMIT_S", 1.5)
    paused = await engine.pause.pause(world.out)
    assert (paused.late, paused.items) == (["item"], {})
    assert "not paused yet: item;" in describe_pause(Record(world.out), paused)[1][0]

    may_end.set()
    assert await run == {}
    assert Record(world.out).item("item").status == "paused"


@pytest.mark.parametrize("at_once", [1, 2])
async def test_an_item_whose_old_machine_is_stopping_is_paused_and_can_go_on_elsewhere(world, monkeypatch, at_once):
    begun, may_end, stopping, may_stop = (asyncio.Event() for _ in range(4))
    ran = []

    @step
    async def pipeline(ws):
        ran.append(await ws.read("id"))
        if ran == ["item", "other", "other"]:
            begun.set()
            await may_end.wait()

    async def stop(self, id):
        stopping.set()
        await may_stop.wait()

    world.limits["at_once"] = 1
    await world.run(pipeline, {id: {"id": id} for id in ("item", "other")})
    world.limits["at_once"] = at_once
    add_event(world.out, "machine_runs", id="left", use="tests.support.fakes:FakeSandboxProvider", options={})
    monkeypatch.setattr(FakeSandboxProvider, "stop", stop)
    first = asyncio.create_task(world.run(pipeline, None, redo=["pipeline"]))
    await asyncio.gather(begun.wait(), stopping.wait())
    paused = await engine.pause.pause(world.out, "item", lambda count: may_stop.set())
    assert (paused.items["item"].status, paused.items["item"].kept.machines, paused.late) == ("paused", {}, [])

    reader = Record(world.out).follow("item")
    assert not reader.goes_on(fold(reader.look())), "nobody has to wait for the first command to end"
    await resume(world.out, {"item": How(pipeline, world.settings)}, "item")
    may_end.set()
    await first
    assert ran == ["item", "other", "other", "item"]


async def test_a_request_that_names_another_command_pauses_nothing(world, monkeypatch):
    """Such as one that was meant for the command before."""
    monkeypatch.setattr(runner, "_LOOK_S", 0.01)

    @step
    async def pipeline(ws):
        Record(world.out).ask_to_pause("item", "the one before")
        await asyncio.sleep(0.1)

    assert (await world.run_one(pipeline)).status == "done"
    assert not [*world.out.rglob(".*")]


async def killed_before_its_end(world):
    path = world.out / "item/events.jsonl"
    path.write_text("".join(line for line in path.open() if '"item_ended"' not in line))


async def killed_after_it_was_asked_for_again(world):
    add_event(world.out, "item_queued", **queued("item", pipeline="pipeline")[0].data)


async def without_its_outcome(world):
    path = world.out / "item/item.json"
    path.write_text(json.dumps({name: told for name, told in json.loads(path.read_text()).items() if name in ASKED}))


async def cancelled_while_its_end_is_written(world):
    run, loop, end = asyncio.current_task(), asyncio.get_running_loop(), ItemWriter.end

    def end_and_stop(self, *arguments):
        loop.call_soon_threadsafe(run.cancel)
        time.sleep(0.05)
        return end(self, *arguments)

    with pytest.MonkeyPatch.context() as patch, pytest.raises(asyncio.CancelledError):
        patch.setattr(ItemWriter, "end", end_and_stop)
        await resume(world.out, {"item": How(pipeline, world.settings)}, redo=["pipeline"])
    run.uncancel()


ASKED = ("format", "version", "pipeline", "command", "settings", "name", "run", "input", "output")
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
    before = await world.run(pipeline, ITEMS, command=Command("/somewhere", "guide.py:pipeline"))
    await break_off(world)
    seen = []

    def look(event):
        if event.kind == "items_chosen":
            record = Record(world.out)
            status = record.state().items["item"].status
            seen.append((world.outcomes().get("item"), status, "output" in record.folders("item")))

    await world.run(pipeline, None, on_event=look)
    assert seen == [(before["item"], "done", True) if ended else (None, "waiting", False)]
    assert world.outcomes() == before


async def test_what_was_typed_for_an_item_stays_with_it(world):
    typed = [Command("/somewhere", "guide.py:pipeline", None, (f"run.attempts={n}",)) for n in range(3)]
    await world.run(pipeline, ITEMS, command=typed[0])
    hows = {id: How(pipeline, world.settings, typed[n]) for n, id in enumerate(ITEMS, start=1)}
    await resume(world.out, hows, "item", redo=["pipeline"])

    record = Record(world.out)
    assert [record.command(id) for id in ITEMS] == [typed[1], typed[0]]
    assert json.loads((world.out / "other/item.json").read_text())["input"] == {"folder": f"{world.items}/other"}


def test_whoever_follows_several_items_gets_each_event_once_and_those_of_an_item_in_their_order(tmp_path):
    reader = Record(tmp_path).follow()

    def write(id: str, *events: tuple[str, float], rest: str = "") -> None:
        path = tmp_path / id / "events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.with_name("item.json").write_text(json.dumps({"format": FORMAT}))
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
    path = world.out / "item/events.jsonl"
    *lines, last = map(json.loads, path.read_text().splitlines()[:4])
    latest = last["at"] if clock == 0 else lines[-1]["at"]  # So it never ends before something in it began.
    last["at"] += clock
    path.write_text("\n".join([*map(json.dumps, [*lines, last]), '{"kind": "te']))
    reader = Record(world.out).follow()

    died = reader.look()[-1]
    assert (died.kind, died.data, died.at) == ("item_stopped", {"how": "died"}, latest)
    assert reader.look() == []

    await world.run_one(pipeline)
    assert [event.kind for event in reader.look()][:2] == ["item_queued", "item_started"]
    assert Record(world.out).events().count(died) == 1
    told = json.loads((world.out / "item/item.json").read_text())
    assert told["ran"][0]["to"] == round(died.at, 6)


@pytest.mark.parametrize("state_of", [Record.state, lambda record: _read(record)[2]], ids=["state", "show"])
def test_the_page_of_a_run_has_what_happened_while_its_events_were_read(tmp_path, monkeypatch, state_of):
    def write(id, *events):
        with (tmp_path / id / "events.jsonl").open("a") as file:
            file.writelines(json.dumps(vars(event)) + "\n" for event in events)

    def read_and_end(self, *arguments, **how):
        events = read(self, *arguments, **how)
        if events and events[0].item == "a":
            write("a", Event("item_ended", 9, "a", data={"status": "done", "reason": None, "problems": []}))
        return events

    for id in ("a", "b"):
        (tmp_path / id).mkdir()
        (tmp_path / id / "item.json").write_text(json.dumps({"format": FORMAT}))
        write(id, *queued(id, at=1), Event("item_started", 2, id))
    read = _Place.read
    monkeypatch.setattr(_Place, "read", read_and_end)
    assert state_of(Record(tmp_path)).items["a"].status == "done", "or one that began after it seems to run beside it"


def test_texts_that_could_not_be_written_come_before_the_next_event_with_the_time_at_which_they_began(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a/item.json").write_text(json.dumps(dict.fromkeys(ASKED) | {"format": FORMAT}))
    (tmp_path / "a/events.jsonl").write_text(json.dumps(vars(queued("a", at=0)[0])) + "\n")
    item, append = RecordWriter(tmp_path, Secrets([]), RunState()).item("a"), ItemWriter._append
    assert item.take()
    for reply, at, text in ((1, 1.0, "One "), (1, 1.2, "heron"), (2, 1.3, "Two"), (1, 1.4, "."), (2, 1.5, " herons.")):
        item.write(Event("text", at, "a", "pipe", {"text": text}, "1", reply))
    ends = [Event("reply_ended", at, "a", "pipe", {}, "1", 1) for at in (1.6, 1.7)]

    def full():
        raise OSError("No space left on device")

    with pytest.MonkeyPatch.context() as patch, pytest.raises(OSError):
        patch.setattr(ItemWriter, "_append", lambda self, event: append(self, event) if event.reply == 1 else full())
        item.write(ends[0])
    item.write(ends[1])

    def kept():
        return [(event.at, event.data.get("text")) for event in Record(tmp_path).events("a") if event.reply]

    assert kept() == [(1.0, "One "), (1.2, "heron."), (1.3, "Two herons."), (1.7, None)]
    for at in (2.0, 2.5, 3.5, 300.0):
        item.write(Event("text", at, "a", "pipe", {"text": f"{at}"}, "1", 1))
    assert kept()[4:] == [(2.0, "2.0"), (2.5, "2.5"), (3.5, "3.5"), (300.0, "300.0")], "or it seems to be quiet"
    item.close()


def test_an_item_that_starts_during_a_look_has_not_died(tmp_path, monkeypatch):
    path = tmp_path / "a/events.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("")
    path.with_name("item.json").write_text(json.dumps({"format": FORMAT}))
    read = _Place.read

    def read_late(*arguments, **named):
        path.write_text('{"kind": "item_started", "at": 1, "item": "a"}\n')
        return read(*arguments, **named)

    monkeypatch.setattr(_Place, "read", read_late)
    assert Record(tmp_path).follow().look() == []


async def test_an_item_that_another_command_finished_while_its_run_starts_is_not_run_again(world, monkeypatch):
    ran = []

    @step
    async def pipeline(ws):
        ran.append(await ws.read("id"))

    @contextmanager
    def and_another_command(records, count):
        with new_run(records, count) as made:
            yield made
        with ThreadPoolExecutor() as threads:
            hows = {"b": How(pipeline, world.settings)}
            threads.submit(asyncio.run, resume(world.out, hows, "b")).result()

    monkeypatch.setattr(runner, "new_run", and_another_command)
    await world.run(pipeline, {id: {"id": id} for id in ("a", "b")})
    assert (ran, world.state.items.keys()) == (["b", "a"], {"a"})


@pytest.mark.parametrize("queued", [True, False])
async def test_a_redo_that_is_killed_before_it_starts_keeps_what_was_asked_for(world, monkeypatch, queued):
    @step
    async def pipeline(ws, amount=0): ...

    def killed(*_, **__):
        raise asyncio.CancelledError

    await world.run(pipeline, {"a": {}}, command=Command("/somewhere", "guide.py:pipeline"))
    world.arguments["amount"] = 1
    how = How(pipeline, world.settings, Command("/somewhere", "guide.py:pipeline", changes=("pipeline.amount=1",)))
    with monkeypatch.context() as patch, pytest.raises(asyncio.CancelledError):
        if queued:
            patch.setattr("minicomb.engine.record.shutil.rmtree", killed)
        else:
            patch.setattr(ItemWriter, "write", killed)
        await resume(world.out, {"a": how}, redo=["pipeline"])
    told = json.loads((world.out / "a/item.json").read_text())
    assert told["command"]["changes"] == ["pipeline.amount=1"]
    assert told["settings"]["pipeline"] == ({"amount": 1} if queued else {}), "the old output was made without it"
