"""Pausing an item or a run, as a crash that somebody makes, and going on after it."""

import asyncio
import time

import pytest

from minicomb import Agent, step
from minicomb.engine.record.record import Record
from minicomb.engine.run import runner
from minicomb.engine.run.pause import pause


@pytest.fixture(autouse=True)
def quick(monkeypatch) -> None:
    monkeypatch.setattr(runner, "_LOOK_S", 0.05)


@step
async def one_page(ws):
    await Agent("writer").work(ws, "Write page.md.", writes="page.md")


def add(reply, text):
    reply.write("page.md", (reply.read("page.md") if reply.exists("page.md") else "") + text)


async def test_an_item_that_is_paused_in_a_reply_makes_place_and_goes_on_there(world):
    is_written = asyncio.Event()

    async def writer(reply):
        add(reply, f"{reply.session} ")
        if len(world.replies("writer")) == 1:
            is_written.set()
            await asyncio.Event().wait()

    world.agent("writer", writer)
    world.limits["at_once"] = 1
    run = await world.start(one_page, {"a": {}, "b": {}}, until=is_written)
    paused = await pause(world.out, "a")

    assert (paused.items["a"].status, paused.ran, paused.late) == ("paused", {"a"}, [])
    assert not paused.items["a"].kept.machines and not paused.items["a"].unsaved
    assert (await run).keys() == {"b"}, "the next one took its place"
    assert {id: item.status for id, item in world.state.items.items()} == {"a": "paused", "b": "done"}
    assert world.open_sandboxes == 0

    items = await world.run(one_page, None)
    assert items["a"].status == "done", items["a"].reason
    assert len(world.replies("writer")) == 3
    assert items["a"].files == {"page.md": "1 1 "}, "it went on in its session, with the page as it was"


async def test_a_pause_of_all_that_is_left_starts_nothing(world, monkeypatch):
    is_written, ask = asyncio.Event(), Record.ask_to_pause

    def ask_slowly(*given):
        """So that the item stops before `pause` gets to the next one."""
        ask(*given)
        time.sleep(0.3)

    async def writer(reply):
        if not is_written.is_set():
            is_written.set()
            await asyncio.Event().wait()
        reply.write("page.md", "Rain.")

    world.agent("writer", writer)
    world.limits["at_once"] = 1
    run = await world.start(one_page, {id: {} for id in "abcd"}, until=is_written)

    monkeypatch.setattr(Record, "ask_to_pause", ask_slowly)
    async with asyncio.timeout(20):
        assert (await pause(world.out, "b")).items["b"].status == "paused", "it was the next, and is not held up by a"
    assert Record(world.out).item("a").status == "running"
    assert (await pause(world.out)).items.keys() == {"a", "b", "c", "d"}
    assert await run == {}
    record = Record(world.out)
    assert [event.item for event in record.events() if event.kind == "item_started"] == ["a"]
    assert {item.status for item in record.state().items.values()} == {"paused"}

    assert {item.status for item in (await world.run(one_page, None)).values()} == {"done"}


async def test_the_time_limit_stands_still_during_a_pause(world, monkeypatch):
    loop, passed = asyncio.get_running_loop(), 0
    clocks = {loop: loop.time, time: time.time}
    for each, clock in clocks.items():
        monkeypatch.setattr(each, "time", lambda clock=clock: clock() + passed)
    works = asyncio.Event()

    async def writer(reply):
        nonlocal passed
        passed += 400
        if len(world.replies("writer")) in (1, 2):
            works.set()
            await asyncio.Event().wait()
        await asyncio.sleep(5 if len(world.replies("writer")) == 3 else 0)
        reply.write("page.md", "Rain.")

    world.agent("writer", writer)
    world.limits["item_timeout_s"] = 1000
    for _ in range(2):
        run = await world.start(one_page, {"item": {}}, until=works)
        await pause(world.out)
        await run
        works.clear()
        passed += 5000

    item = await world.run_one(one_page)
    assert (item.status, item.reason) == ("failed", "it took longer than 1000 s"), "it worked for 1200 s in all"
    item = await world.run_one(one_page)
    assert item.status == "done", "after a failure, it has all of its time again"
