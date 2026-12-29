"""The parts of an item's work, as its page and that of an attempt show them."""

from typing import Any

import pytest
from rich.text import Text

from minicomb import LLM, Agent, Rubric, check, step, verify
from minicomb.cli import main
from minicomb.cli.item_page import item_page, live_item_page, part_page
from minicomb.engine.events import Event, ItemState, fold
from minicomb.engine.history import History, Part
from minicomb.engine.record import open_record
from minicomb.harbor import solve
from tests.support.world import score


@check
def is_long(ws):
    if len(ws.read("page.md")) < 20:
        yield "page.md is too short"


def told(part: Part) -> tuple[Any, ...]:
    return part.number, part.step, part.agent, f"{part.attempt}/{part.attempts}", part.passed, part.outcome


def plain(lines: list[Text]) -> str:
    return "\n".join(line.plain for line in lines)


async def test_every_turn_loop_verify_and_solve_is_a_part_and_so_is_a_step_with_none_of_them(world):
    quality = Rubric(LLM("judge"), {"clear": "It is clear.", "true": "It is true."}, points=5, minimum_each=4)

    @step
    async def prepare(ws):
        ws.write("topic.md", "rain")

    @step
    async def draft(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[is_long, quality])

    @step
    async def pipeline(ws):
        await prepare(ws)
        await draft(ws)
        await LLM("editor").ask("A title?")
        await verify(ws, [is_long])
        await solve(ws, Agent("solver"), times=2)

    def writer(turn):
        turn.write("page.md", "Rain." if turn.number == 1 else "Rain falls from the clouds.")
        return f"Reply {turn.number}"

    quote = ("page.md", "Rain")
    verdicts = [{"clear": score(n, quote, why=f"Fog {n}."), "true": score(5, quote, why="Yes.")} for n in (2, 4)]
    world.agent("writer", writer)
    world.llm("judge", verdicts)
    world.llm("editor", ["On rain"])
    world.agent("solver")
    world.trials(lambda trial: trial.number - 1)
    await world.run_one(pipeline)

    events = open_record(world.out).events()
    parts = History("item", events).parts
    item = fold(events).items["item"]

    assert list(map(told, parts)) == [
        (0, "pipeline/prepare", "", "0/0", None, "done"),
        (1, "pipeline/draft", "writer", "1/3", False, ""),
        (2, "pipeline/draft", "writer", "2/3", False, ""),
        (3, "pipeline/draft", "writer", "3/3", True, ""),
        (4, "pipeline", "editor", "0/0", None, ""),
        (5, "pipeline", "", "0/0", True, ""),
        (6, "pipeline", "solver", "0/0", None, ""),
    ]
    assert [turn.agent for turn in parts[2].turns] == ["writer", "judge"]
    assert sum(part.tokens for part in parts) == item.tokens
    assert sum(part.cost_usd for part in parts) == pytest.approx(item.cost_usd)

    page = plain(item_page(item, parts, 0, 100)).splitlines()
    assert page[2].split() == ["step", "agent", "attempt", "time", "cost"]
    assert page[4].endswith("1 problem: page.md is too short")
    assert page[5].endswith("1 problem: clear 2/5")
    assert page[8].split() == ["✓", "5", "pipeline", "checks", "0:00", "passed"]
    assert page[9].endswith("1 of 2 trials passed")

    second = plain(part_page(item, parts[2], 0, 100))
    assert "Reply 2" in second
    assert '"points"' not in second, "the page says what the verdict means instead"
    assert "✓ is_long   ✗ rubric 7 of 10 points" in second
    assert second.index("clear   2 of 5 points, and it needs 4") < second.index("Fog 2.") < second.index("It is clear.")
    assert second.index("true   5 of 5 points") < second.index("Yes.")


async def test_what_a_check_verifies_itself_is_not_the_end_of_the_attempt(world):
    @check
    async def both(ws):
        for problem in (await verify(ws, [is_long])).problems:
            yield problem
        yield "it has no title"

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[both], attempts=1)

    world.agent("writer", lambda turn: turn.write("page.md", "Rain."))
    await world.run_one(pipeline)

    (part,) = History("item", open_record(world.out).events()).parts
    assert part.problems == ("page.md is too short", "it has no title")


async def test_the_pages_say_where_the_files_are_that_the_checks_turned_down(world, capsys):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[is_long], attempts=2)

    world.agent("writer", lambda turn: turn.write("page.md", f"Rain {turn.number}."))
    await world.run_one(pipeline)

    def show(*arguments: str) -> str:
        assert main(["show", str(world.out), "item", *arguments]) == 0
        return capsys.readouterr().out

    folder = next(world.out.glob("items/item/calls/*.work/files"))
    assert (folder / "page.md").read_text() == "Rain 2."
    assert f"last attempt   {folder}/\n" in show()
    assert f"{folder}/\n" in show("2")
    assert f"{folder}/\n" not in show("1"), "the record has only those of the last attempt"
    assert main(["show", str(world.out), "item", "3"]) == 2
    assert "item has no attempt 3; it has 1 to 2" in capsys.readouterr().err


def events_of(*happened: tuple[Any, ...]) -> list[Event]:
    """One a second, in the step `pipe/draft` of the item `a`, or of none if it is about the run."""
    events = []
    for at, (kind, data) in enumerate(happened, start=1):
        of_run, of_item = kind.startswith("run_"), kind.startswith("item_")
        step = None if of_run or of_item else "pipe/draft"
        events.append(Event(kind, at, None if of_run else "a", step, data))
    return events


RUN = ("run_started", {"pipeline": "pipe", "items": ["a"], "only": []})
ATTEMPT = {"attempts": 3, "agent": "writer"}
BEGUN = [("item_started", {}), ("step_started", {}), ("attempt_started", {"attempt": 1, **ATTEMPT})]


@pytest.mark.parametrize("died", [False, True])
def test_an_attempt_that_was_cut_off_did_not_fail_and_the_next_run_goes_on(died):
    end = [] if died else [("step_ended", {"outcome": "failed"}), ("run_ended", {})]
    again = [("item_started", {}), ("step_started", {}), ("attempt_started", {"attempt": 2, **ATTEMPT})]
    found = ("checks_ended", {"passed": True, "problems": [], "results": []})
    parts = History("a", events_of(RUN, *BEGUN, *end, RUN, *again, found)).parts

    assert [(part.number, part.run, part.attempt, part.outcome) for part in parts] == [
        (1, 1, 1, "stopped"),
        (2, 2, 2, ""),
    ]
    assert parts[0].ended_at == (4 if died else 5), "not when the next run began"

    item = ItemState("a", "done", started_at=1, ended_at=9)
    page = plain(item_page(item, parts, 0, 100)).splitlines()
    assert "stopped" in page[3]
    assert page[4].strip() == "started again"
    assert "passed" in page[5]


def test_a_page_that_is_followed_fits_the_screen_and_ends_with_what_the_agent_did_last():
    problems = {"passed": False, "problems": ["The page is too short. " * 9], "results": []}
    loop = [
        each
        for n in range(2, 9)
        for each in (("checks_ended", problems), ("attempt_started", {"attempt": n, **ATTEMPT}))
    ]
    work = [("tool", {"text": f"bash: ls {n}"}) for n in range(50)]
    events = events_of(RUN, *BEGUN, *loop, ("turn_started", {"agent": "writer"}), *work)
    item = fold(events).items["a"]

    for width, height in ((40, 14), (100, 24), (200, 60)):
        page = live_item_page(item, History("a", events).parts, 0, width, height)
        assert len(page) <= height
        assert max(line.cell_len for line in page) <= width
        assert page[-1].plain == "  → bash: ls 49"
        assert any(" 8 " in line.plain for line in page), "the attempt that runs"
