"""A run whose items fail one after the other for the same reason."""

import time

import pytest

from minicomb import LLM, MinicombError, step
from minicomb.cli import main
from minicomb.cli.display import display
from minicomb.engine.record.record import ItemWriter, Record

ITEMS = {name: {} for name in ("adder", "bee", "crab", "dove", "eel")}
USED_UP = "HTTP 429, come back in {}:00:00: the plan is used up"


@step
async def ask_once(ws):
    await LLM("judge").ask("Is it good?")


def used_up(times):
    return [MinicombError(USED_UP.format(hours)) for hours in range(times)]


async def test_no_more_items_start_and_the_same_command_goes_on(world, capsys):
    world.limits["at_once"] = 1
    world.llm("judge", ["Yes.", *used_up(3), *["Yes."] * 4])

    with display() as show:
        first = await world.run(ask_once, ITEMS, on_event=show)

    assert [item.status for item in first.values()] == ["done", "failed", "failed", "failed"]
    line = f"No more items start, because several in a row failed like this: {USED_UP.format(2)}"
    assert sum(line in printed for printed in capsys.readouterr().out.splitlines()) == 1
    assert main(["show", "--records", str(world.records)]) == 0
    assert "Waiting  1\n" in capsys.readouterr().out

    second = await world.run(ask_once, ITEMS)

    assert {item.status for item in second.values()} == {"done"}
    assert world.state.no_more is None


async def test_an_item_that_got_its_place_before_the_stop_does_not_start_after_it(world, monkeypatch):
    ran, take = [], ItemWriter.take
    world.limits["at_once"] = 2

    @step
    async def fail(ws):
        ran.append(await ws.read("id"))
        raise RuntimeError("a bug")

    def slowly(self):  # So the item after them has its place, and not its lock, when the third one fails.
        if self.id == "dove" and world.out.exists() and len(ran) >= 2:
            while Record(world.out).state().count("failed") < 3:
                time.sleep(0.01)
            time.sleep(0.05)
        return take(self)

    monkeypatch.setattr(ItemWriter, "take", slowly)
    await world.run(fail, {name: {"id": name} for name in ITEMS})
    assert sorted(ran) == ["adder", "bee", "crab"]
    assert world.state.no_more


@pytest.mark.parametrize("between", ["Yes.", MinicombError("HTTP 400: too long")])
async def test_failures_that_are_not_all_alike_do_not_stop_the_others(world, between):
    world.limits["at_once"] = 1
    world.llm("judge", [*used_up(2), between, *used_up(1), "Yes."])

    assert (await world.run(ask_once, ITEMS))["eel"].status == "done"


async def test_items_that_always_fail_do_not_keep_the_others_from_their_turn(world):
    @step
    async def read_page(ws):
        if not await ws.exists("page.md"):
            raise RuntimeError("a bug")

    items = {**ITEMS, "eel": {"page.md": "It is long."}}
    world.limits["at_once"] = 1
    assert "eel" not in await world.run(read_page, items)
    assert (await world.run(read_page, items))["eel"].status == "done"
