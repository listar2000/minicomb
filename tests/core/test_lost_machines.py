"""Sandboxes that end without a warning, and with them the machine that holds the history of an item, if it has one.

The item starts again by itself and reuses its finished calls, as when a run is resumed.
"""

import asyncio

import pytest

from minicomb import Agent, check, step
from minicomb.engine.record import open_record
from minicomb.harbor import solve
from tests.support.world import only_layers


async def test_a_lost_machine_costs_no_call_that_had_finished(world):
    noticed = []

    @step
    async def pipeline(ws):
        await Agent("scout").work(ws, "Collect facts in facts.md.")
        try:
            await Agent("writer").work(ws, "Write page.md.")
        except Exception as error:
            noticed.append(error)
        return await ws.files()

    def writer(turn):
        if len(world.turns("writer")) == 1:
            turn.write("half.md", "Half done.")
            world.lose_machines()
        turn.write("page.md", turn.read("facts.md"))

    world.agent("scout", lambda turn: turn.write("facts.md", "Rain is water."))
    world.agent("writer", writer)
    item = await world.run_one(pipeline)

    assert item.value == ["facts.md", "page.md"], item.reason
    assert item.files["page.md"] == "Rain is water."
    assert (len(world.turns("scout")), len(world.turns("writer"))) == (1, 2)
    assert noticed == [], "it is nothing that a pipeline could repair"
    assert world.open_sandboxes == 0


async def test_a_loop_that_loses_its_machine_goes_on_from_the_last_turn_it_finished(world):
    @check
    def three_lines(ws):
        found = len(ws.read("draft.md").split())
        if found < 3:
            yield f"draft.md has {found} lines and needs 3"

    @step
    async def pipeline(ws):
        return (await Agent("writer").work(ws, "Write draft.md.", until=[three_lines], attempts=3)).attempts

    def writer(turn):
        if (turn.chat, turn.number) == (1, 2):
            world.lose_machines()
        turn.write("draft.md", (turn.read("draft.md") if turn.exists("draft.md") else "") + f"line-{turn.chat} ")

    world.agent("writer", writer)
    item = await world.run_one(pipeline)

    assert item.files == {"draft.md": "line-1 line-2 line-2 "}, item.reason
    assert item.value == 3
    turns = world.turns("writer")
    assert [(turn.chat, turn.number) for turn in turns] == [(1, 1), (1, 2), (2, 1), (2, 2)]
    assert "Write draft.md." in turns[2].message, "the new chat knows nothing yet"
    assert "draft.md has 1 lines and needs 3" in turns[2].message


@only_layers
@pytest.mark.parametrize("saved", [0, 1])
async def test_a_loop_goes_on_from_the_last_turn_that_a_save_holds(world, saved):
    @check
    def two_facts(ws):
        if len(ws.read("facts.md").split()) < 2:
            yield "one fact is not enough"

    @step
    async def pipeline(ws):
        await Agent("scout").work(ws, "Collect facts in facts.md.", until=[two_facts])
        await Agent("writer").work(ws, "Write page.md.")

    async def scout(turn):
        if saved and len(world.turns("scout")) == 2:
            while not open_record(world.out).item("item").kept.save:
                await asyncio.sleep(0.01)
            world.may_save.clear()
        facts = turn.read("facts.md") if turn.exists("facts.md") else ""
        turn.write("facts.md", f"{facts}{len(world.turns('scout'))} ")

    def writer(turn):
        if len(world.turns("writer")) == 1:
            world.lose_machines()
        turn.write("page.md", turn.read("facts.md"))

    if not saved:
        world.may_save.clear()
    world.agent("scout", scout)
    world.agent("writer", writer)
    item = await world.run_one(pipeline)

    facts = "1 3 " if saved else "3 4 "
    assert item.files == {"facts.md": facts, "page.md": facts}, item.reason
    assert len(world.turns("writer")) == 2


async def test_trials_that_run_elsewhere_finish_and_are_not_repeated(world):
    trials_run, machine_is_lost = asyncio.Barrier(3), asyncio.Event()

    @step
    async def pipeline(ws):
        _, trials = await asyncio.gather(
            Agent("writer").work(ws, "Write notes.md.", writes="notes.md"),
            solve(ws.at("task"), Agent("solver"), times=2),
        )
        return trials.pass_rate

    async def writer(turn):
        if len(world.turns("writer")) == 1:
            await trials_run.wait()
            world.lose_machines()
            machine_is_lost.set()
        turn.write("notes.md", "Notes.")

    async def trial(run):
        await trials_run.wait()
        await machine_is_lost.wait()
        await asyncio.sleep(0.05)
        return 1.0

    world.agent("writer", writer)
    world.agent("solver")
    world.trials(trial)
    item = await world.run_one(pipeline, {"task/task.toml": ""})

    assert item.value == 1, item.reason
    assert (len(world.turns("writer")), len(world.trial_runs)) == (2, 2)


async def test_an_item_gives_up_only_when_new_machines_do_not_help(world):
    @step
    async def pipeline(ws):
        for number in range(await ws.json("pages.json")):
            await Agent("writer").work(ws, "Write the next page.", writes=f"{number}.md")

    def writer(turn):
        if not turn.exists("0.md") and turn.read("pages.json") == "1":
            world.lose_machines()  # Each time.
        elif len(world.turns("writer")) % 2:
            world.lose_machines()
        for number in range(4):
            turn.write(f"{number}.md", "Page.")

    world.agent("writer", writer)
    goes_on = await world.run_one(pipeline, {"pages.json": "4"})
    pages = len(world.turns("writer"))
    world.out = world.folder / "another"
    gives_up = await world.run_one(pipeline, {"pages.json": "1"})

    assert goes_on.status == "done", goes_on.reason
    assert pages == 8, "each page was lost once, and the pages before it were there"
    assert gives_up.status == "failed"
    assert len(world.turns("writer")) == pages + 3
    assert world.open_sandboxes == 0
