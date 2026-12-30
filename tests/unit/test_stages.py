"""The stages of a pipeline, which are read from what its items did, and the graph of them."""

import asyncio
import io
import json
import re
import subprocess
import sys
import time
from contextlib import suppress

import pytest
from rich.console import Console

from minicomb import LLM, Agent, Reject, check, step, verify
from minicomb.cli import main
from minicomb.cli.display import _draw
from minicomb.cli.graph_page import graph_page
from minicomb.engine.events import Event, RunState, fold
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
    assert next(row for row in rows if "scout" in row).count("│") > 2
    assert sum("painter" in row and "writer" in row for row in rows) == 0, "one above the other"
    assert "checks" in draw(world)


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


async def test_steps_at_once_do_not_lead_to_each_other_by_their_own_code(world):
    """The painter is done before the writer is asked, but the two steps overlap."""

    @step
    async def pipeline(ws):
        await asyncio.gather(picture(ws.fork()), text(ws.fork()))
        await LLM("critic").ask("Good?")

    @step
    async def picture(ws):
        await LLM("painter").ask("What?")
        await asyncio.sleep(0.05)

    @step
    async def text(ws):
        await asyncio.sleep(0.03)
        await LLM("writer").ask("What?")

    for name in ("painter", "writer", "critic"):
        world.llm(name, lambda _: "This.")
    await world.run_one(pipeline)

    _, stages = read(world)
    critic = ("", "critic")
    assert columns(stages) == {("picture", "painter"): 0, ("text", "writer"): 0, critic: 1}
    assert [stage.then for stage in stages.values()] == [{critic: 1}, {critic: 1}, {}]


async def test_an_item_stands_at_the_branch_that_goes_on_or_broke(world):
    seen = {}
    drafted = asyncio.Event()

    @step
    async def pipeline(ws):
        await asyncio.gather(LLM("painter").ask("What?"), text(ws), LLM("printer").ask("What?"), idle(ws.fork()))

    @step
    async def idle(ws):
        await asyncio.sleep(60)

    @step
    async def text(ws):
        await LLM("planner").ask("What?")
        await LLM("writer").ask("And now?")
        drafted.set()
        await asyncio.sleep(60)

    async def paint(_):
        await drafted.wait()
        seen.update(read(world)[1])
        raise ValueError("no paint")

    async def wait(_):
        await asyncio.sleep(60)

    world.llm("painter", paint)
    world.llm("printer", wait)
    for name in ("planner", "writer"):
        world.llm(name, lambda _: "This.")
    assert (await world.run_one(pipeline)).status == "failed"

    painter, planner, writer = ("", "painter"), ("text", "planner"), ("text", "writer")
    assert columns(seen) == {painter: 0, planner: 0, ("", "printer"): 0, ("idle", ""): 0, writer: 1}
    assert [seen[name].items for name in (painter, planner, writer)] == [
        {"item": "running"},
        {"item": "done"},
        {"item": "done"},
    ], "the painter does not lead to the writer"
    stages = read(world)[1]
    assert [stages[name].items for name in (painter, planner, writer)] == [
        {"item": "failed"},
        {"item": "done"},
        {"item": "done"},
    ]
    assert stages["", "printer"].items == stages["idle", ""].items == {}, "it was cancelled there"


async def test_stages_stand_in_the_order_in_which_most_items_come_to_them(world):
    """Three items skip two of them, and the first one goes through these the other way round."""

    @step
    async def pipeline(ws):
        await LLM("planner").ask("What?")
        for name in (await ws.read("then.txt")).split():
            await LLM(name).ask("And now?")
        await LLM("printer").ask("Print it.")

    for name in ("planner", "writer", "critic", "printer"):
        world.llm(name, lambda _: "This.")
    ways = ["critic writer", "", "", "", "writer critic", "writer critic"]
    await world.run(pipeline, {f"item-{n}": {"then.txt": way} for n, way in enumerate(ways)})

    _, stages = read(world)
    planner, writer, critic, printer = (("", name) for name in ("planner", "writer", "critic", "printer"))
    assert columns(stages) == {planner: 0, writer: 1, critic: 2, printer: 3}
    assert stages[planner].then == {printer: 3, writer: 2, critic: 1}
    assert [stage.back for stage in stages.values()] == [{}, {}, {writer: 1}, {}]


async def test_what_ends_a_loop_was_not_sent_back(world):
    @step
    async def pipeline(ws):
        with suppress(Reject):
            await Agent("writer").work(ws, "Write page.md.", until=[is_long], attempts=8, patience=2)
        with suppress(ValueError):
            await LLM("critic").ask("Good?")

    def judge(_):
        raise ValueError("no reply")

    world.llm("critic", judge)
    world.agent("writer", lambda reply: reply.write("page.md", "Fog."))
    await world.run_one(pipeline)
    stage, critic = read(world)[1].values()
    assert (len(stage.sent_back), stage.attempts, stage.found) == (1, 2, {"is_long": 1})
    assert stage.items == critic.items == {"item": "done"}, "the pipeline went on without them"


async def test_a_round_can_begin_with_checks(world):
    @step
    async def pipeline(ws):
        while not (await verify(ws, [is_long])).passed:
            await Agent("writer").work(ws, "Write page.md.")

    world.agent(
        "writer", lambda reply: reply.write("page.md", "Fog." if len(world.replies("writer")) < 2 else "Rain falls.")
    )
    await world.run_one(pipeline, {"page.md": ""})
    assert "↺ 2 back to checks" in draw(world)


async def test_what_comes_after_a_saved_call_comes_from_it(world):
    seen = []

    @step
    async def pipeline(ws):
        await LLM("scout").ask("Where?")
        await Agent("writer").work(ws, "Write.")
        await Agent("editor").work(ws, "Shorten.")
        if not seen:
            seen.append({})
            raise ValueError("a bug, which is fixed when the run goes on")
        await Agent("painter").work(ws, "Paint.")

    world.llm("scout", lambda _: "Here.")
    for name in ("writer", "editor"):
        world.agent(name, lambda reply: "Done.")
    world.agent("painter", lambda reply: seen.append(read(world)[1]))
    await world.run(pipeline, {"heron": {}})
    await world.run(pipeline, {"heron": {}})

    stages = seen[1]
    scout, writer, editor, painter = (("", name) for name in ("scout", "writer", "editor", "painter"))
    assert columns(stages) == {scout: 0, writer: 1, editor: 2, painter: 3}
    assert [stage.then for stage in stages.values()] == [{writer: 1}, {editor: 1}, {painter: 1}, {}]
    assert [stage.items["heron"] for stage in stages.values()] == ["done", "done", "done", "running"]


async def test_a_run_that_goes_on_in_a_later_round_does_not_count_the_earlier_ones_again(world):
    """The writer's calls and the reviews of the first two rounds were saved, the first review by the second run. The
    judge is asked again."""
    seen = []

    @step
    async def pipeline(ws):
        await LLM("scout").ask("Where?")
        for n in range(3):
            await Agent("writer").work(ws, f"Write page {n}.")
            await review(ws, n)
            await LLM("judge").ask("Good?")

    @step
    async def review(ws, n):
        await LLM("critic").ask(f"Good, page {n}?")
        await LLM("editor").ask("Shorter?")

    def reply(name, *, fails):
        def script(_):
            if len(world.requests(name)) == fails:
                raise ValueError("no reply")
            return "Yes."

        world.llm(name, script)

    world.agent("writer", lambda reply: seen.append(read(world)[1]))
    for name, fails in {"scout": 3, "critic": 0, "editor": 1, "judge": 0}.items():
        reply(name, fails=fails)
    await world.run(pipeline, {"heron": {}})
    await world.interrupt(pipeline, {"heron": {}}, agent="writer", reply=3)

    for run in range(3):
        _, stages = read(world)
        assert [name for _, name in stages] == ["scout", "writer", "critic", "editor", "judge"]
        assert [list(stage.then) for stage in stages.values()] == [[there] for there in list(stages)[1:]] + [[]]
        assert [stage.back for stage in stages.values()] == [{}, {}, {}, {}, {("", "writer"): 2}]
        ended = await world.run(pipeline, {"heron": {}})
        assert ended["heron"].status == ("failed" if run == 0 else "done")
    assert [stage.items for stage in seen[1].values()] == [{"heron": "done"}, {"heron": "running"}, {}, {}, {}], (
        "it has to come to the last three again"
    )


async def test_a_loop_that_begins_with_its_checks_is_one_stage(world):
    """So is one that was cut off, and one that was rejected and may try again."""
    waiting = []

    @step
    async def pipeline(ws):
        await LLM("scout").ask("Where?")
        await Agent("writer").work(ws, "Write page.md.", until=[is_long], attempts=2, check_first=True)

    def write(reply):
        waiting.append(read(world)[1]["", "writer"].items)

    world.llm("scout", lambda _: "Here.")
    world.agent("writer", write)
    world.limits["at_once"] = 1
    items = {"heron": {"page.md": "Fog."}, "otter": {"page.md": "Fog."}}
    await world.interrupt(pipeline, items, agent="writer", reply=2)
    await world.run(pipeline, items)
    await world.run(pipeline, items, again=["rejected"])

    _, stages = read(world)
    assert columns(stages) == {("", "scout"): 0, ("", "writer"): 1}
    assert not any(stage.back for stage in stages.values())
    writer = stages["", "writer"]
    assert writer.items == {"heron": "rejected", "otter": "rejected"}
    assert {part.attempt for part in writer.sent_back} == {1}, "before the first one, there was nothing to send back"
    assert {"heron": "running", "otter": "waiting"} in waiting, "the otter was rejected, and comes later"


async def test_an_item_can_be_cut_off_at_several_stages(world):
    written = asyncio.Event()

    @step
    async def pipeline(ws):
        await asyncio.gather(text(ws.fork()), *(picture(ws.fork(), name) for name in ("painter", "printer")))

    @step
    async def text(ws):
        await Agent("writer").work(ws, "Write.")
        written.set()

    @step
    async def picture(ws, agent):
        await Agent(agent).work(ws, "Paint.")

    async def paint(reply):
        if not written.is_set():
            await asyncio.sleep(60)
        return "Done."

    world.agent("writer", lambda reply: "Done.")
    for name in ("painter", "printer"):
        world.agent(name, paint)
    run = await world.start(pipeline, {"heron": {}}, until=written)
    run.cancel()
    await asyncio.wait([run])

    _, stages = read(world)
    writer, painter, printer = ("text", "writer"), ("picture", "painter"), ("picture", "printer")
    stood = [stages[name].items["heron"] for name in (writer, painter, printer)]
    assert stood == ["done", "waiting", "waiting"]

    await world.run(pipeline, {"heron": {}})
    assert columns(read(world)[1]) == {writer: 0, painter: 0, printer: 0}, "the saved call led to none of the others"


async def test_a_run_that_goes_on_with_an_item_did_not_send_it_back(world):
    """It asks the LLM again, and finds the loop again that it saved. Where the code broke in the first run is no stage
    any more."""
    disk_is_full = True

    @step
    async def pipeline(ws):
        if disk_is_full:
            raise OSError("no space left")
        await LLM("scout").ask("Where?")
        await Agent("writer").work(ws, "Write.")
        await Agent("painter").work(ws, "Paint.")
        await verify(ws, [])

    world.llm("scout", lambda _: "Here.")
    for agent in ("writer", "painter"):
        world.agent(agent, lambda reply: "Done.")
    await world.run(pipeline, {"heron": {}})
    assert {name: stage.items for name, stage in read(world)[1].items()} == {("", ""): {"heron": "failed"}}

    disk_is_full = False
    await world.interrupt(pipeline, {"heron": {}}, agent="painter")
    scout, writer, painter, checks = (("", name) for name in ("scout", "writer", "painter", "checks"))

    _, stages = read(world)
    assert stages[painter].items == {"heron": "waiting"}
    assert "· 1 waiting" in draw(world)

    await world.run(pipeline, {"heron": {}})

    _, stages = read(world)
    assert columns(stages) == {scout: 0, writer: 1, painter: 2, checks: 3}
    assert [len(stage.parts["heron"]) for stage in stages.values()] == [2, 1, 2, 1]
    assert [stage.then for stage in stages.values()] == [{writer: 1}, {painter: 1}, {checks: 1}, {}]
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

    items = ["heron", "lynx", "newt", "otter"]
    events = [event("run_started", 0, pipeline="book", only=[], items=items)]
    for n, item in enumerate(items[:3]):
        events += [event("item_started", 0, item), event("step_started", 0, item)]
        events.append(event("reply_started", 0, item, "pain\x1b[31mter", n, model="m"))
    usage = {"input_tokens": 0, "output_tokens": 0, "cost_usd": None}
    events.append(event("usage", 1, "heron", "pain\x1b[31mter", 0, **usage))
    events.append(event("reply_ended", 60, "heron", "pain\x1b[31mter", 0, outcome="done", error=None))
    events.append(event("reply_started", 60, "lynx", "writer", 3, model="m"))
    for n, item in enumerate(items[1:3], 1):
        events.append(event("retry_started", 61, item, reply=n, error="busy", retry=1, retries=3, wait_s=9))

    state = fold(events)
    stages = Stages(events).read(state.items)
    page = [line.plain for line in graph_page(state, stages, 90, 100)]
    painter = [line.partition("│")[2].partition("│")[0].strip() for line in page]
    assert "painter" in painter
    assert "\x1b" not in "".join(page)
    assert next(line for line in painter if "━" in line).count("━") == round(26 * 3 / 4), "of all items of the run"
    assert "median 1:00   $ ?" in painter, "how long the others will be here is not known, and neither is the cost"
    assert "".join(page).count("↻") == 2, "on the card of the newt, and in the totals"
    assert "↻ 1 retrying" in painter, "the lynx is at two stages, and it is not known which one retries"


async def test_a_run_can_be_followed_and_shown_as_a_graph(world, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "100")
    await six_stages(world, items=2)
    out = str(world.out)

    assert main(["show", out]) == 0
    assert f"minicomb show {out} --graph" in capsys.readouterr().out.replace("\\\n", "")
    assert main(["show", out, "--graph"]) == 0
    shown = capsys.readouterr().out
    assert "agent5" in shown and "item-1" not in shown.partition("See what stopped")[0]
    assert "--graph" not in shown
    assert main(["watch", out, "--graph"]) == 1, "the items were rejected"
    assert "agent5" in capsys.readouterr().out

    code = f"import sys; hook = sys.excepthook; from minicomb.cli import main; main(['show', {out!r}, '--graph'])"
    checked = subprocess.run(
        [sys.executable, "-c", f"{code}; sys.exit(sys.excepthook is not hook)"], capture_output=True
    )
    assert checked.returncode == 0, "netext sets a hook of its own when it is imported"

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
