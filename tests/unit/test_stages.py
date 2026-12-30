"""The stages of a pipeline, which are read from what its items did, and the graph of them."""

import asyncio
import io
import json
import re
import time

import pytest
from rich.console import Console

from minicomb import LLM, Agent, Reject, check, step, verify
from minicomb.cli import main
from minicomb.cli.display import _draw
from minicomb.cli.graph_page import graph_page
from minicomb.engine.events import Event, RunState, Status, fold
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
            if "good" in (await LLM("critic").ask(await ws.read("page.md"))).lower():
                return
        raise Reject("three rounds were not enough")

    @step
    async def prepare(ws):
        await ws.write("page.md", "Rain.")
        seen.setdefault(0, read(world)[1])

    @step
    async def draft(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[is_long], attempts=2)

    seen = {}

    def write(reply):
        reply.write("page.md", "Fog." if reply.number == 1 else "Rain falls from the clouds.")
        seen[len(world.replies("writer"))] = read(world)[1]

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

    assert seen[0][first].items == {"heron": "running"}, "a step without an agent, while it runs"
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
    scout, painter, writer, checks = (("", name) for name in ("scout", "painter", "writer", "checks"))
    assert columns(stages) == {scout: 0, painter: 1, writer: 1, checks: 2}
    assert stages[scout].then == {painter: 1, writer: 1}
    assert stages[painter].then == stages[writer].then == {checks: 1}
    assert not any(stage.back for stage in stages.values())
    took = [part.ended_at - part.started_at for part in stages[writer].parts["item"]]
    assert max(took) <= stages[writer].median_s(0) < sum(took), "what runs at once takes its time once"
    rows = draw(world).splitlines()
    assert sum("painter" in row and "writer" in row for row in rows) == 0, "one above the other"


async def test_calls_of_a_step_at_once_have_no_part_in_each_other(world):
    """The first chapter is printed before the others are written. Only the next round goes back, all of it once."""

    @step
    async def pipeline(ws):
        for _ in range(3):
            await asyncio.gather(*(chapter(ws.fork(), n) for n in range(3)))
            await asyncio.gather(*(LLM("critic").ask(f"Is chapter {n} good?") for n in range(3)))

    @step
    async def chapter(ws, n):
        for name in ("writer", "editor", "printer"):
            await LLM(name).ask(f"Chapter {n}?")

    async def write(_):
        await asyncio.sleep(0.02 * (len(world.requests("writer")) % 3))
        return "Rain."

    world.llm("writer", write)
    for name in ("editor", "printer", "critic"):
        world.llm(name, lambda _: "Yes.")
    await world.run_one(pipeline)

    _, stages = read(world)
    writer, editor, printer = (("chapter", name) for name in ("writer", "editor", "printer"))
    critic = ("", "critic")
    assert columns(stages) == {writer: 0, editor: 1, printer: 2, critic: 3}
    assert [stage.then for stage in stages.values()] == [{editor: 1}, {printer: 1}, {critic: 1}, {}]
    assert [stage.back for stage in stages.values()] == [{}, {}, {}, {writer: 2}]


async def test_an_item_stands_at_the_branch_that_goes_on_or_broke(world):
    seen = {}
    written = asyncio.Event()

    @step
    async def pipeline(ws):
        await asyncio.gather(LLM("painter").ask("What?"), text(ws), LLM("printer").ask("What?"))

    @step
    async def text(ws):
        await LLM("writer").ask("What?")
        written.set()
        await asyncio.sleep(60)

    async def paint(_):
        await written.wait()
        seen.update(read(world)[1])
        raise ValueError("no paint")

    async def wait(_):
        await asyncio.sleep(60)

    world.llm("painter", paint)
    world.llm("writer", lambda _: "This.")
    world.llm("printer", wait)
    assert (await world.run_one(pipeline)).status == "failed"

    def stand(stages: dict[Name, Stage]) -> list[dict[str, Status]]:
        return [stages[name].items for name in (("", "painter"), ("text", "writer"), ("", "printer"))]

    assert stand(seen) == [{"item": "running"}, {"item": "done"}, {"item": "running"}]
    assert stand(read(world)[1]) == [{"item": "failed"}, {"item": "done"}, {}], "it was cancelled at the printer"


async def test_a_run_that_goes_on_in_a_later_round_does_not_count_the_earlier_ones_again(world):
    """The writer's calls and the reviews are saved. The judge is asked again."""
    seen = []
    is_fixed = False

    @step
    async def pipeline(ws):
        for n in range(3):
            await Agent("writer").work(ws, f"Write page {n}.")
            await LLM("judge").ask("Good?")
            await review(ws, n)
        if not is_fixed:
            raise ValueError("a bug between two stages")
        await Agent("painter").work(ws, "Paint.")

    @step
    async def review(ws, n):
        await LLM("critic").ask(f"Good, page {n}?")
        await LLM("editor").ask("Shorter?")

    for name in ("critic", "editor", "judge"):
        world.llm(name, lambda _: "Yes.")
    world.agent("writer", lambda reply: seen.append(read(world)[1]))
    world.agent("painter", lambda reply: "Done.")
    writer, judge, critic, editor = ("", "writer"), ("", "judge"), ("review", "critic"), ("review", "editor")

    await world.interrupt(pipeline, {"heron": {}}, agent="writer", reply=3)
    assert read(world)[1][writer].items == {"heron": "waiting"}
    await world.run(pipeline, {"heron": {}})
    assert [stage.items for stage in seen[-1].values()] == [{"heron": "running"}, {}, {}, {}], "it comes there again"
    is_fixed = True
    await world.run(pipeline, {"heron": {}})

    stages, painter = read(world)[1], ("", "painter")
    assert columns(stages) == {writer: 0, judge: 1, critic: 2, editor: 3, painter: 4}
    assert [stage.then for stage in stages.values()] == [{judge: 1}, {critic: 1}, {editor: 1}, {painter: 1}, {}]
    assert [stage.back for stage in stages.values()] == [{}, {}, {}, {writer: 2}, {}]


async def test_a_loop_that_begins_with_its_checks_is_one_stage(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[is_long], attempts=2, check_first=True)

    world.agent("writer", lambda reply: reply.write("page.md", "Fog."))
    await world.run_one(pipeline, {"page.md": "Fog."})

    ((name, writer),) = read(world)[1].items()
    assert (name, writer.items) == (("", "writer"), {"item": "rejected"})
    assert [part.attempt for part in writer.sent_back] == [1], "the last one ended it, and nothing was before the first"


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
async def test_the_graph_fits_the_terminal(world, width, monkeypatch):
    monkeypatch.setenv("TERM", "dumb")  # Agents often have such a terminal, and rich takes any size for 80x25 there.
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
    assert width != 80 or re.search("agent5.*agent4.*agent3", whole), "the second row goes on from right to left"


def test_a_card_says_what_is_known_about_its_stage():
    def event(kind, at, item=None, agent="", reply=None, **data):
        data |= {"agent": agent} if agent else {}
        return Event(kind, at, item, "book" if item else None, data, reply=reply)

    items = ["heron", "lynx", "newt"]
    events = [event("run_started", 0, pipeline="book", only=[], items=items)]
    for n, item in enumerate(items):
        events += [event("item_started", 0, item), event("step_started", 0, item)]
        events.append(event("reply_started", 0, item, "painter", n, model="m"))
    events.append(event("usage", 1, "heron", reply=0, input_tokens=0, output_tokens=0, cost_usd=None))
    events.append(event("reply_ended", 60, "heron", "painter", 0, outcome="done", error=None))
    events.append(event("reply_started", 60, "lynx", "writer", 3, model="m"))
    for n, item in enumerate(items[1:], 1):
        events.append(event("retry_started", 61, item, reply=n, error="busy", retry=1, retries=3, wait_s=9))

    state = fold(events)
    page = [line.plain for line in graph_page(state, Stages(events).read(state.items), 90, 100)]
    painter = [line.partition("│")[2].partition("│")[0].strip() for line in page]
    assert "median 1:00   $ ?" in painter, "how long the others will be here is not known, and neither is the cost"
    assert "↻ 1 retrying" in painter, "the lynx is at two stages, and it is not known which one retries"


async def test_a_run_can_be_followed_and_shown_as_a_graph(world, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "100")
    await six_stages(world, items=2)
    out = str(world.out)

    assert main(["show", out]) == 0
    assert f"minicomb show {out} --graph" in capsys.readouterr().out.replace("\\\n", "")
    assert main(["show", out, "--graph"]) == 0
    assert "agent5" in capsys.readouterr().out
    assert main(["watch", out, "--graph"]) == 1, "the items were rejected"
    assert "agent5" in capsys.readouterr().out
    assert main(["show", out, "item-1", "--graph"]) == 2
    assert "it takes no item" in capsys.readouterr().err

    assert main(["show", out, "--json"]) == 0
    stage = json.loads(capsys.readouterr().out)["stages"][5]
    assert (stage["step"], stage["agent"], stage["items"]["item-1"]) == ("", "agent5", "done")
    assert stage["back"] == [{"step": "", "agent": "agent2", "times": 2}]

    lines = (world.out / "events.jsonl").read_text().splitlines(keepends=True)
    (world.out / "events.jsonl").write_text("".join(lines[:9]))  # As if the process had died.
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 1000)
    assert main(["show", out, "--json"]) == 0
    assert all(stage["median_seconds"] < 100 for stage in json.loads(capsys.readouterr().out)["stages"])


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
