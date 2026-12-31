"""Resuming: which saved calls a second run reuses, shown by counting what the fakes were asked again.

An item runs again only if it did not end or it failed, so most tests stop the first run with a bug late in the
pipeline and then repair it.
"""

import asyncio
import os
import subprocess
import sys
from asyncio import create_task, gather
from contextlib import suppress
from dataclasses import dataclass
from itertools import count

import pytest

from minicomb import LLM, Agent, Reject, Version, check, step, verify
from minicomb.engine.line import digest
from minicomb.engine.record import open_record
from minicomb.errors import WorkspaceBusy
from minicomb.harbor import solve
from tests.support.fakes import FakeHarness  # noqa: F401  (a test names it in the settings)
from tests.support.this_machine import Harness  # noqa: F401  (the same)


class Bug:
    """A bug in a pipeline that is repaired after the first run, or after more of them."""

    def __init__(self, runs=1):
        self.runs = runs

    def strike(self):
        if self.runs:
            self.runs -= 1
            raise RuntimeError("a bug late in the pipeline")


def research_then_write(bug=None):
    @step(writes="facts.md")
    async def research(ws):
        await Agent("scout").work(ws, "Collect facts in facts.md.")

    @step(writes="page.md")
    async def write(ws):
        await Agent("writer").work(ws, "Write page.md.")

    @step
    async def pipeline(ws):
        await research(ws)
        await write(ws)
        if bug:
            bug.strike()

    return pipeline


def scout(reply):
    reply.write("facts.md", f"Facts by {os.getpid()}.")


KILLED_RUN = f"""
import asyncio, os, sys
from pathlib import Path
from {__name__} import open_record, research_then_write, scout
from tests.support.world import World

world = World(Path(sys.argv[1]))
world.history = sys.argv[2]
world.agent("scout", scout)

async def die(reply):
    while world.history == "layers" and not open_record(world.out).item("item").kept.save:
        await asyncio.sleep(0.01)  # What no save has yet would be done again.
    os._exit(7)

world.agent("writer", die)
asyncio.run(world.run_one(research_then_write()))
"""


async def test_after_a_crash_only_the_interrupted_call_is_repeated(world):
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    command = [sys.executable, "-c", KILLED_RUN, world.folder, world.history]
    killed = subprocess.run(command, env=environment, timeout=20)
    assert killed.returncode == 7, "the process died while the writer worked"
    assert not open_record(world.out).live
    with (world.out / "items/item/events.jsonl").open("a") as events:
        events.write('{"kind": "te')  # A crash can also cut the last line short.

    world.agent("scout", scout)
    world.agent("writer", lambda reply: reply.write("page.md", reply.read("facts.md")))
    item = await world.run_one(research_then_write())

    assert item.status == "done", item.reason
    assert (len(world.replies("scout")), len(world.replies("writer"))) == (0, 1)
    assert item.files["page.md"].startswith("Facts by ")
    assert item.files["page.md"] != f"Facts by {os.getpid()}."
    assert open_record(world.out).state().items["item"].status == "done"


async def test_a_call_is_made_again_only_when_something_it_depends_on_changes(world):
    measured = []

    def version(number):
        """What a pipeline file holds before and after an edit that changes no name."""
        if number == 1:

            @check
            def good(ws, minimum=1):
                return [] if ws.exists("draft.md") else ["draft.md is missing"]

            @step
            async def measure(ws, unit):
                measured.append(await LLM("clerk").ask(f"Measure it in {unit}."))
        else:

            @check
            def good(ws, minimum=1):
                return [] if len(ws.read("draft.md")) >= minimum else ["draft.md is too short"]

            @step
            async def measure(ws, unit):
                measured.append(await LLM("clerk").ask(f"Measure it in {unit}, more or less."))

        return good, measure

    good, measure = version(1)
    now = {"topic": "Rain", "log": "All went well.", "prompt": "Write.", "good": good, "measure": measure, "unit": "cm"}

    @step
    async def pipeline(ws):
        await ws.write("topic.md", now["topic"])
        logs = ws.fork()
        await logs.write("one.log", now["log"])
        await Agent("writer").work(ws, now["prompt"], until=[now["good"]], reading={"logs": logs})
        await now["measure"](ws, now["unit"])
        raise ValueError("a bug that nobody repairs, so the item runs every time")

    async def calls_with(**change):
        now.update(change)
        await world.run_one(pipeline)
        return len(world.replies("writer")), len(measured)

    def writer(reply):
        reply.write("draft.md", "Draft.")

    def clerk(request):
        return "About 20."

    world.agent("writer", writer)
    world.llm("clerk", clerk)
    good, measure = version(2)
    assert await calls_with() == (1, 1)
    assert await calls_with() == (1, 1)
    assert await calls_with(unit="mm") == (1, 2)
    assert await calls_with(measure=measure) == (1, 3)
    assert await calls_with(log="Line 3 is wrong.") == (2, 3)
    assert await calls_with(prompt="Write well.") == (3, 3)
    assert await calls_with(good=good) == (4, 3)
    assert await calls_with(good=good.bind(minimum=2)) == (5, 3)
    table = {"model": "writer/2"}
    world.agent("writer", writer, **table)
    assert await calls_with() == (6, 3)
    table["options"] = {"effort": "high"}
    world.agent("writer", writer, **table)
    assert await calls_with() == (7, 3)
    table["harness"] = f"{__name__}:{world.harness.split(':')[1]}"  # The same one under another name.
    world.agent("writer", writer, **table)
    assert await calls_with() == (8, 3)
    world.llm("clerk", clerk, model="clerk/2")
    assert await calls_with() == (8, 4)
    world.agent("writer", writer, **table, reply_timeout_s=60, provider="elsewhere", sandbox="elsewhere")
    world.llm("clerk", clerk, model="clerk/2", provider="elsewhere")
    world.limits["retries"] = 5
    assert await calls_with() == (8, 4), "no call depends on where a model runs, or on the settings of the run"
    assert await calls_with(topic="Snow") == (9, 5)


async def test_a_call_does_not_depend_on_files_that_it_says_it_does_not_see(world):
    now = {}

    @check(sees="page.md")
    def finished(ws):
        ws.read("page.md")

    @check
    def sees_everything(ws):
        ws.read("page.md")

    @step
    async def pipeline(ws):
        await ws.write("log.md", now["log"])
        await ws.write("topic.md", now["topic"])
        for name, good in [("narrow", finished), ("wide", sees_everything)]:
            await Agent(name).work(ws.fork(), "Write page.md.", sees="topic.md", writes="page.md", until=[good])
        raise ValueError("a bug that nobody repairs, so the item runs every time")

    async def replies_with(**change):
        now.update(change)
        await world.run_one(pipeline)
        return len(world.replies("narrow")), len(world.replies("wide"))

    for name in ("narrow", "wide"):
        world.agent(name, lambda reply: reply.write("page.md", "Page."))
    assert await replies_with(log="One.", topic="Rain") == (1, 1)
    assert await replies_with() == (1, 1)
    assert await replies_with(log="Two.") == (1, 2), "a check that may read everything may judge otherwise now"
    assert await replies_with(topic="Snow") == (2, 3)


async def test_checks_run_again_only_when_a_file_that_they_see_has_changed(world):
    now, ran = {}, []

    @check(sees="page.md")
    def finished(ws):
        ran.append(ws.read("page.md"))

    @step
    async def pipeline(ws):
        await ws.write("log.md", now["log"])
        await ws.write("page.md", now["page"])
        await verify(ws, [finished])
        raise ValueError("a bug that nobody repairs, so the item runs every time")

    async def runs_with(**change):
        now.update(change)
        await world.run_one(pipeline)
        return len(ran)

    assert await runs_with(log="One.", page="Rain") == 1
    assert await runs_with(log="Two.") == 1
    assert await runs_with(page="Snow") == 2


async def test_a_command_is_run_again_only_when_something_it_depends_on_changes(world):
    now, printed = {"command": "echo", "size": "1", "page": "Rain", "log": "One."}, []

    @step
    async def pipeline(ws):
        await ws.write("log.md", now["log"])
        await ws.write("page.md", now["page"])
        differ = f"{now['command']} $RANDOM$RANDOM$RANDOM"
        printed.append((await ws.run(differ, sees="page.md", env={"SIZE": now["size"]})).stdout)
        raise ValueError("a bug that nobody repairs, so the item runs every time")

    async def is_run_with(**change):
        now.update(change)
        await world.run_one(pipeline)
        return printed[-1] not in printed[:-1]

    assert await is_run_with()
    assert not await is_run_with(log="Two.")
    for change in ({"page": "Snow"}, {"size": "2"}, {"command": "echo -n"}):
        assert await is_run_with(**change), change


async def test_a_command_that_succeeded_is_not_run_again(world):
    bug = Bug()
    built, tested = [], []

    @step
    async def pipeline(ws):
        differ = "echo $RANDOM$RANDOM$RANDOM"
        assert (await ws.run(f"{differ} > built.txt", writes="built.txt")).exit_code == 0
        built.append(await ws.read("built.txt"))
        await Agent("writer").work(ws, "Write page.md.")
        test = await ws.run(f"{differ}; exit 1")
        assert test.exit_code == 1
        tested.append(test.stdout)
        bug.strike()

    world.agent("writer", lambda reply: reply.write("page.md", "Page."))
    await world.run_one(pipeline)
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    assert built[0] == built[1]
    assert tested[0] != tested[1], "one that failed is run again"
    assert len(world.replies("writer")) == 1, "a build differs each time, and everything after it depends on it"


async def test_the_same_call_made_twice_is_two_calls(world):
    bug = Bug()
    drafts = []

    @step
    async def draft(ws):
        await Agent("writer").work(ws, "Write draft.md.")

    @step
    async def pipeline(ws):
        forks = [ws.fork() for _ in range(3)]
        await gather(*(draft(fork) for fork in forks))
        drafts.append([await fork.read("draft.md") for fork in forks])
        bug.strike()

    world.agent("writer", lambda reply: reply.write("draft.md", f"Draft {reply.session}"))
    await world.run_one(pipeline)
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    first, second = drafts
    assert sorted(first) == ["Draft 1", "Draft 2", "Draft 3"]
    assert second == first
    assert len(world.replies("writer")) == 3


@pytest.mark.parametrize(
    "case", ["one between them is refused", "one is cancelled", "commands", "a failed command", "a step named run"]
)
async def test_equal_calls_keep_their_own_results(world, monkeypatch, case):
    """Two draw a ticket each, in two runs, and something happens to a call beside them."""
    tickets, drawn, slow, begun = count(1), [], [], asyncio.Event()

    @step
    async def draw(ws):
        return next(tickets)

    @step
    async def visit(ws):
        return (await ws.run("od -An -N8 -tu8 /dev/urandom", sees=[])).stdout

    @step
    async def try_out(ws):
        with suppress(Reject):
            await ws.run("false")
        return next(tickets)

    @step
    async def run(ws):
        return await draw(ws)

    async def slow_digest(*about):
        if slow:
            begun.set()
            await asyncio.sleep(slow.pop(0))
        return await digest(*about)

    @step
    async def pipeline(ws):
        is_first, forks = not drawn, [ws.fork(), ws.fork()]
        if case == "commands":
            await forks[0].write("id", "a" if is_first else "b")
            await forks[1].write("id", "b")
            found = [await visit(fork) for fork in forks]
        elif case == "a failed command":
            for name, fork in zip("ab", forks, strict=True):
                await fork.write("id", name)
            found = [await try_out(forks[0]) if is_first else None, await try_out(forks[1])]
        elif case == "a step named run":
            if not is_first:
                await ws.run("true")
            found = [await run(fork) for fork in forks]
        else:
            slow[:] = [0.1, 0] if is_first else [0, 0.1]  # Their files are read in another order in the second run.
            calls = [create_task(draw(forks[0])), create_task(draw(forks[0])), create_task(draw(forks[1]))]
            if case == "one is cancelled" and is_first:
                await begun.wait()
                calls[0].cancel()
            one, refused, other = await gather(*calls, return_exceptions=True)
            assert isinstance(one, asyncio.CancelledError) == (case == "one is cancelled" and is_first)
            assert isinstance(refused, WorkspaceBusy)
            found = [one, other]
        drawn.append(found)
        raise ValueError("a bug that nobody repairs, so the item runs every time")

    monkeypatch.setattr("minicomb.engine.call.digest", slow_digest)
    await world.run_one(pipeline)
    await world.run_one(pipeline)

    first, second = drawn
    assert second[1] == first[1] and second[0] != second[1]
    assert second[0] == first[0] or case in ("one is cancelled", "a failed command")


async def test_an_edited_pipeline_keeps_the_equal_calls_of_each_step_with_the_same_arguments(world):
    def visit_in(version):
        if version == 1:

            @step
            async def visit(ws, city):
                await Agent("writer").work(ws, "Write note.md.")
        else:

            @step
            async def visit(ws, city):
                """Its source is another one, and nothing else."""
                await Agent("writer").work(ws, "Write note.md.")

        return visit

    async def notes_of(cities, visit):
        @step
        async def pipeline(ws):
            forks = {city: ws.fork() for city in cities}
            for city, fork in forks.items():
                await visit(fork, city)
            notes.append({city: await fork.read("note.md") for city, fork in forks.items()})
            raise ValueError("a bug that nobody repairs, so the item runs every time")

        await world.run_one(pipeline)
        return notes[-1]

    notes = []
    world.agent("writer", lambda reply: reply.write("note.md", str(len(world.replies("writer")))))
    assert await notes_of(["Paris", "Rome", "Oslo"], visit_in(1)) == {"Paris": "1", "Rome": "2", "Oslo": "3"}
    assert await notes_of(["Rome", "Oslo"], visit_in(2)) == {"Rome": "2", "Oslo": "3"}
    assert await notes_of(["Bonn", "Oslo"], visit_in(2)) == {"Bonn": "4", "Oslo": "3"}, "nobody knows whose it was"


async def test_a_rejection_that_was_caught_is_raised_again(world):
    bug = Bug()

    @check
    def rhymes(ws):
        yield "draft.md does not rhyme"

    @step
    async def pipeline(ws):
        try:
            await Agent("poet").work(ws, "Write a poem in draft.md.", until=[rhymes], attempts=2)
        except Reject as rejection:
            await ws.copy("draft.md", of=rejection.version)
            problems = list(rejection.problems)
        bug.strike()
        return problems

    world.agent("poet", lambda reply: reply.write("draft.md", f"Poem {reply.number}"))
    await world.run_one(pipeline)
    item = await world.run_one(pipeline)

    assert item.value == ["draft.md does not rhyme"], item.reason
    assert item.files == {"draft.md": "Poem 2"}
    assert len(world.replies("poet")) == 2


async def test_an_item_that_ended_runs_again_only_if_asked_and_goes_on_from_its_last_attempt(world):
    @check
    def finished(ws):
        if "end" not in ws.read("draft.md"):
            yield "draft.md has no end"

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write a story in draft.md.", until=[finished], attempts=1)

    def writer(reply):
        reply.write("draft.md", reply.read("draft.md") + ", the end." if reply.exists("draft.md") else "A start")

    world.agent("writer", writer)
    items = {"new": {}, "nearly": {"draft.md": "A start"}}
    first = await world.run(pipeline, items)
    second = await world.run(pipeline, items)
    assert (first["new"].status, first["nearly"].status) == ("rejected", "done")
    assert second == first
    assert len(world.replies("writer")) == 2

    third = await world.run(pipeline, items, rejected=True)

    assert third["new"].status == "done", third["new"].reason
    assert third["new"].files == {"draft.md": "A start, the end."}
    assert third["nearly"] == first["nearly"]
    (reply,) = world.replies("writer")[2:]
    assert "Write a story in draft.md." in reply.message
    assert "draft.md has no end" in reply.message


async def test_a_loop_that_was_cut_off_goes_on_from_the_last_attempt_it_finished(world):
    @check
    def three_lines(ws):
        found = len(ws.read("draft.md").split())
        if found < 3:
            yield f"draft.md has {found} lines and needs 3"

    @step
    async def pipeline(ws):
        return (await Agent("writer").work(ws, "Write draft.md.", until=[three_lines], attempts=3)).attempts

    def writer(reply):
        count = len(world.replies("writer"))
        reply.write("draft.md", (reply.read("draft.md") if reply.exists("draft.md") else "") + f"line-{count} ")
        if count == 4:
            raise RuntimeError("the harness broke, which cuts the loop off a second time")

    world.agent("writer", writer)
    await world.interrupt(pipeline, {"item": {}}, agent="writer", reply=2)
    failed = await world.run_one(pipeline)
    assert failed.status == "failed"
    item = await world.run_one(pipeline)

    assert item.files == {"draft.md": "line-1 line-3 line-5 "}, item.reason
    replies = world.replies("writer")
    assert len(replies) == 5
    assert replies[4].session > replies[3].session, "nobody goes on in a session that broke for good"
    for reply, found in ((replies[2], 1), (replies[4], 2)):
        assert "Write draft.md." in reply.message
        assert f"draft.md has {found} lines and needs 3" in reply.message
    assert item.value == 3


async def test_redo_starts_the_items_that_called_the_step_again_even_when_done(world):
    @step
    async def research(ws):
        await Agent("scout").work(ws, "Collect facts in facts.md.")

    @step
    async def draft(ws):
        await Agent("writer").work(ws, "Write page.md.")

    @step
    async def write(ws):
        await draft(ws)

    @step
    async def pipeline(ws):
        await research(ws)
        if await ws.exists("wanted"):
            await write(ws)

    world.agent("scout", scout)
    world.agent("writer", lambda reply: reply.write("page.md", f"Page {reply.session}"))
    items = {"page": {"wanted": ""}, "facts": {}}
    await world.run(pipeline, items)
    started = world.state.items["facts"].started_at
    outcomes = await world.run(pipeline, items, redo=["write"])

    assert outcomes["page"].files["page.md"] == "Page 2", outcomes["page"].reason
    assert (len(world.replies("scout")), len(world.replies("writer"))) == (2, 2)
    assert world.state.items["facts"].started_at == started, "it never called the step"


async def test_redo_leaves_the_result_of_an_equal_call_in_another_step(world):
    @step
    async def report(ws):
        await ws.write("total", totals[-1])

    @step
    async def left(ws):
        await report(ws)

    @step
    async def right(ws):
        await report(ws)

    @step
    async def pipeline(ws):
        forks = ws.fork(), ws.fork()
        await left(forks[0])
        await right(forks[1])
        return [await fork.read("total") for fork in forks]

    totals = ["wrong"]
    await world.run_one(pipeline)
    totals.append("correct")
    item = await world.run_one(pipeline, redo=["left"])

    assert item.value == ["correct", "wrong"], item.reason


@pytest.mark.parametrize("asked", [{"redo": ["write"]}, {"rejected": True}])
async def test_what_was_asked_for_again_is_not_forgotten_when_that_run_breaks_off(world, asked):
    @check
    def finished(ws):
        yield "draft.md has no end"

    @step
    async def write(ws):
        await Agent("writer").work(ws, "Write a story in draft.md.", until=[finished], attempts=1)

    @step
    async def pipeline(ws):
        await write(ws)

    def writer(reply):
        if reply.session == 2:
            raise RuntimeError("the harness broke")
        reply.write("draft.md", "A start")

    world.agent("writer", writer)
    ends = [(await world.run_one(pipeline, **options)).status for options in ({}, asked, {})]

    assert ends == ["rejected", "failed", "rejected"]
    assert len(world.replies("writer")) == 3


async def test_a_rejected_item_that_runs_again_gets_a_new_judgement(world):
    ready = False
    ran = []

    @check
    def linked(ws):
        ran.append("linked")
        return []

    @check
    def published(ws):
        ran.append("published")
        return [] if ready else ["the site does not answer"]

    @step
    async def visit(ws):
        ran.append("visit")
        if not ready:
            raise Reject("the museum is closed today")

    @step
    async def pipeline(ws):
        await verify(ws, [linked])
        if await ws.exists("ticket"):
            await visit(ws)
        else:
            (await verify(ws, [published])).require()

    world.limits["at_once"] = 1
    items = {"page": {}, "trip": {"ticket": ""}}
    first = await world.run(pipeline, items)
    assert {item.status for item in first.values()} == {"rejected"}
    ran.clear()
    ready = True
    second = await world.run(pipeline, items, rejected=True)

    assert {item.status for item in second.values()} == {"done"}
    assert sorted(ran) == ["published", "visit"], "what passed is not checked again"


@dataclass(frozen=True)
class Draft:
    size: float
    files: Version


async def test_a_step_without_a_loop_is_saved_whole_with_the_value_it_returned(world):
    bug = Bug()

    @check
    def rule(ws):
        return None

    @step
    async def measure(ws, writer, rule, sizes):
        await writer.session(ws).say("Write measured.md.")
        await ws.run("true")
        fork = ws.fork()
        await fork.write("draft.md", "Draft.")
        return "cm", [Draft(size, fork.version) for size in sizes]

    @step
    async def pipeline(ws):
        measured = await measure(ws, Agent("writer"), rule=rule, sizes=[0.5, 2])
        bug.strike()
        assert isinstance(measured, tuple)
        unit, (first, second) = measured
        assert unit == "cm" and isinstance(second, Draft)
        return [first.size, second.size, await second.files.files(), await ws.files()]

    world.agent("writer", lambda reply: reply.write("measured.md", "Yes."))
    await world.run_one(pipeline)
    item = await world.run_one(pipeline)

    assert item.value == [0.5, 2, ["draft.md", "measured.md"], ["measured.md"]], item.reason
    assert len(world.replies("writer")) == 1


async def test_verify_and_solve_are_saved_too(world):
    bug = Bug(runs=2)
    ran = []

    @check
    def tidy(ws):
        ran.append(True)
        yield "task.toml is untidy"

    @step
    async def pipeline(ws):
        report = await verify(ws, [tidy])
        trials = await solve(ws, Agent("solver"), times=2)
        bug.strike()
        return [report.problems[0], trials.pass_rate, await trials.logs.read("trial-2/reward.txt")]

    world.agent("solver")
    world.trials([1, 1, 1, 0])
    await world.run_one(pipeline, {"task.toml": ""})
    world.agent("solver", reply_timeout_s=60)
    await world.run_one(pipeline, {"task.toml": ""})
    assert len(world.trial_runs) == 4, "a solver with another time limit may do better or worse"
    item = await world.run_one(pipeline, {"task.toml": ""})

    assert item.value == ["task.toml is untidy", 0.5, "0"], item.reason
    assert (len(ran), len(world.trial_runs)) == (1, 4)
