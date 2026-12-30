"""A run whose items fail one after the other for the same reason."""

import json

import pytest

from minicomb import LLM, MinicombError, step
from minicomb.cli import main
from minicomb.cli.display import display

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
    assert main(["show", str(world.out)]) == 0
    assert "1 item is left." in capsys.readouterr().out
    assert main(["show", str(world.out), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["no_more"].startswith(USED_UP.format(2))

    second = await world.run(ask_once, ITEMS)

    assert {item.status for item in second.values()} == {"done"}
    assert world.state.no_more is None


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
