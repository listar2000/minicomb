"""The stages of a pipeline, which are read from what its items did, and the graph of them."""

import asyncio
import io
import json
import re
import sys

import pytest
from rich.console import Console

from minicomb import LLM, Agent, Reject, check, step, verify
from minicomb.cli import main
from minicomb.cli.display import _draw
from minicomb.cli.graph_page import graph_page
from minicomb.engine.events import RunState, fold
from minicomb.engine.record import open_record
from minicomb.engine.stages import Name, Stage, Stages
from tests.support.world import World


@check
def is_long(ws):
    if len(ws.read("page.md")) < 9:
        yield "page.md is too short"


def read(world: World) -> tuple[RunState, dict[Name, Stage]]:
    events = open_record(world.out).events()
    state = fold(events)
    return state, Stages(events).read(state.items)


def draw(world: World, width: int = 100, height: int | None = None) -> str:
    state, stages = read(world)
    lines = [line.plain for line in graph_page(state, stages, state.ended_at or 0, width, height)]
    assert max(map(len, lines)) <= width
    assert height is None or len(lines) <= height
    return "\n".join(lines)


def columns(stages: dict[Name, Stage]) -> dict[Name, int]:
    return {name: stage.column for name, stage in stages.items()}


async def test_an_agent_in_a_step_is_a_stage_and_work_that_goes_back_to_it_is_counted(world):
    @step
    async def pipeline(ws):
        await prepare(ws)
        for _ in range(3):
            await draft(ws)
            if "good" in (await LLM("critic").ask(ws.read("page.md"))).lower():
                return
        raise Reject("three rounds were not enough")

    @step
    async def prepare(ws):
        ws.write("page.md", "Rain.")

    @step
    async def draft(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[is_long], attempts=2)

    seen = {}

    def write(turn):
        turn.write("page.md", "Fog." if turn.number == 1 else "Rain falls from the clouds.")
        seen[len(world.turns("writer"))] = read(world)[1]

    world.agent("writer", write)
    world.llm("critic", ["Bad.", "Good.", "Bad.", "Bad.", "Bad."])
    world.limits["at_once"] = 1
    await world.run(pipeline, {"heron": {}, "otter": {}})

    state, stages = read(world)
    first, writer, critic = ("prepare", ""), ("draft", "writer"), ("", "critic")
    assert columns(stages) == {first: 0, writer: 1, critic: 2}, "a step that is called again is the same stage"
    assert (stages[first].then, stages[writer].then) == ({writer: 2}, {critic: 2})
    assert stages[critic].back == {writer: 3}, "one round more for the heron, and two for the otter"
    assert stages[writer].items == {"heron": "done", "otter": "done"}
    assert stages[critic].items == {"heron": "done", "otter": "rejected"}, "it ended there"
    assert (len(stages[writer].sent_back), stages[writer].attempts, stages[writer].found) == (5, 10, {"is_long": 5})
    assert sum(stage.cost_usd for stage in stages.values()) == pytest.approx(state.cost_usd)

    assert ("", "critic") not in seen[1]
    assert seen[3]["", "critic"].items == {}, "the heron has to come here again"
    assert seen[3][writer].items == {"heron": "running"}

    page = draw(world)
    for text in (
        "writer",
        "in draft",
        "✓ 2 done",
        "↺ 5/10 sent back",
        "is_long 5",
        "↺ 3 back to writer",
        "✗ 1 rejected",
    ):
        assert text in page
    assert "pipeline   2 items" in page, "the totals are below"


async def test_stages_at_the_same_time_stand_in_one_column(world):
    @step
    async def pipeline(ws):
        await LLM("scout").ask("Where?")
        await asyncio.gather(*(LLM(name).ask("What?") for name in ("painter", "writer", "writer")))
        await verify(ws, [])

    async def slowly(_):
        await asyncio.sleep(0.05)
        return "This."

    for name in ("scout", "painter", "writer"):
        world.llm(name, slowly)
    await world.run_one(pipeline)

    _, stages = read(world)
    scout, painter, writer, checks = (("", name) for name in ("scout", "painter", "writer", ""))
    assert columns(stages) == {scout: 0, painter: 1, writer: 1, checks: 2}
    assert stages[scout].then == {painter: 1, writer: 1}
    assert stages[painter].then == stages[writer].then == {checks: 1}
    assert not any(stage.back for stage in stages.values())
    assert 0.05 <= stages[writer].median_s(0) < 0.09, "what runs at once takes its time once"
    rows = draw(world).splitlines()
    assert next(row for row in rows if "scout" in row).count("│") > 2
    assert sum("painter" in row and "writer" in row for row in rows) == 0, "one above the other"
    assert "checks" in draw(world)


async def test_a_run_that_goes_on_with_an_item_did_not_send_it_back(world):
    """It asks the LLM again, and finds the loop again that it saved."""

    @step
    async def pipeline(ws):
        await LLM("scout").ask("Where?")
        await Agent("writer").work(ws, "Write.")
        await Agent("painter").work(ws, "Paint.")

    world.llm("scout", lambda _: "Here.")
    for agent in ("writer", "painter"):
        world.agent(agent, lambda turn: "Done.")
    await world.interrupt(pipeline, {"heron": {}}, agent="painter")
    scout, writer, painter = ("", "scout"), ("", "writer"), ("", "painter")

    _, stages = read(world)
    assert stages[painter].items == {"heron": "waiting"}
    assert "· 1 waiting" in draw(world)

    await world.run(pipeline, {"heron": {}})

    _, stages = read(world)
    assert columns(stages) == {scout: 0, writer: 1, painter: 2}
    assert [len(stage.parts["heron"]) for stage in stages.values()] == [2, 1, 2]
    assert [stage.then for stage in stages.values()] == [{writer: 1}, {painter: 1}, {}]
    assert not any(stage.back for stage in stages.values())


async def test_a_step_without_an_agent_is_a_stage_while_it_runs(world):
    seen = []

    @step
    async def pipeline(ws):
        seen.append(read(world)[1])
        await prepare(ws)
        await draft(ws)

    @step
    async def prepare(ws):
        seen.append(read(world)[1])

    @step
    async def draft(ws):
        seen.append(read(world)[1])
        await LLM("writer").ask("A page?")

    world.llm("writer", ["Rain."] * 2)
    world.limits["at_once"] = 1
    await world.run(pipeline, {"heron": {}, "otter": {}})

    assert seen[0] == {}, "nothing says yet what comes"
    assert seen[1]["prepare", ""].items == {"heron": "running"}
    assert seen[4]["prepare", ""].items == {"heron": "done", "otter": "running"}
    assert list(seen[5]) == [("prepare", ""), ("draft", "writer")], "the first item showed what is in that step"


async def six_stages(world: World, items: int = 3) -> None:
    @step
    async def pipeline(ws):
        for n in range(6):
            await LLM(f"agent{n}").ask("What?")
        await LLM("agent2").ask("And now?")
        raise Reject("no")

    for n in range(6):
        world.llm(f"agent{n}", lambda _: "This.")
    await world.run(pipeline, {f"item-{n}": {} for n in range(items)})


@pytest.mark.parametrize("width", [24, 40, 80, 100, 200])
async def test_the_graph_fits_the_terminal(world, width):
    await six_stages(world)
    whole = draw(world, width)
    for n in range(6):
        assert f"agent{n}" in whole
    assert "↺ 3 back to agent2" in whole
    assert "✗ 3 rejected" in whole
    for height in (8, 12, 24, 60):
        page = draw(world, width, height)
        assert page.endswith("\n✗ 3 rejected"), "the totals stay"
        assert "  … the rest" in page or all(f"agent{n}" in page for n in range(6))
    first = next(line for line in whole.splitlines() if "agent0" in line)
    assert first.count("agent") == {24: 1, 40: 1, 80: 3, 100: 4, 200: 6}[width]


async def test_a_run_can_be_followed_and_shown_as_a_graph(world, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "100")
    await six_stages(world, items=2)
    out, hook = str(world.out), sys.excepthook

    assert main(["show", out]) == 0
    assert f"minicomb show {out} --graph" in capsys.readouterr().out.replace("\\\n", "")
    assert main(["show", out, "--graph"]) == 0
    shown = capsys.readouterr().out
    assert "agent5" in shown and "item-1" not in shown.partition("See what stopped")[0]
    assert "--graph" not in shown
    assert main(["watch", out, "--graph"]) == 1, "the items were rejected"
    assert "agent5" in capsys.readouterr().out
    assert sys.excepthook is hook

    assert main(["show", out, "--json"]) == 0
    stage = json.loads(capsys.readouterr().out)["stages"][5]
    assert (stage["step"], stage["agent"], stage["items"][1]) == (
        None,
        "agent5",
        {"id": "item-1", "status": "done"},
    )
    assert stage["back"] == [{"step": None, "agent": "agent2", "times": 2}]

    for command in ("watch", "show"):
        assert main([command, out, "item-1", "--graph"]) == 2
        assert "it takes no item" in capsys.readouterr().err


async def test_the_graph_is_drawn_while_the_run_goes_on(world):
    await six_stages(world, items=1)
    *events, ends = open_record(world.out).events()
    screen = Console(file=io.StringIO(), width=100, height=40, force_terminal=True, legacy_windows=False)
    with _draw(screen, events[:9], graph=True, watch="minicomb watch june") as show:
        for event in events[9:-1]:
            show(event)
    drawn = re.sub(r"\x1b\[[^a-zA-Z]*[a-zA-Z]", "", screen.file.getvalue())
    assert "agent5" in drawn and "▸ 1 running" in drawn
    assert "To follow one item: minicomb watch june item-0" in drawn
    assert ends.kind == "run_ended"
