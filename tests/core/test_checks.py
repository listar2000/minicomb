"""Checks: how one is written, what it may do, how a list of them runs, and `verify`."""

import asyncio
import json
import threading

import pytest

from minicomb import Agent, Reject, TransientError, check, json_matches, open_sandbox, step, verify
from tests.support.world import on_fakes


async def report_on(world, files, checks):
    """The report of `checks` on a workspace that holds `files`, and how the item ended."""
    reports = []

    @step
    async def pipeline(ws):
        reports.append(await verify(ws, checks))

    item = await world.run_one(pipeline, files)
    assert item.status == "done", item.reason
    return reports[0], item


async def test_a_check_may_yield_return_or_be_async(world):
    @check
    def yields(ws):
        yield "one"
        yield "two"

    @check
    def returns(ws):
        return ["one", "two"]

    @check
    async def returns_later(ws):
        await asyncio.sleep(0)
        return ["one", "two"]

    @check
    async def yields_later(ws):
        await asyncio.sleep(0)
        yield "one"
        yield "two"

    @check
    def returns_a_string(ws):
        return "one"

    @check
    def returns_nothing(ws):
        return None

    @check
    async def yields_nothing(ws):
        if await ws.exists("missing.md"):
            yield "never"

    report, _ = await report_on(
        world, {}, [returns_nothing, yields_nothing, (yields, returns, returns_later, yields_later, returns_a_string)]
    )

    problems = {result.name: result.problems for result in report.results}
    assert problems == {
        "returns_nothing": (),
        "yields_nothing": (),
        "yields": ("one", "two"),
        "returns": ("one", "two"),
        "returns_later": ("one", "two"),
        "yields_later": ("one", "two"),
        "returns_a_string": ("one",),
    }
    assert [result.passed for result in report.results] == [True, True, False, False, False, False, False]


async def test_a_file_a_check_cannot_read_is_a_problem_like_any_other(world):
    @check
    def visits_every_stop(ws):
        yield "the title is too long"
        yield from (f"{stop} is not visited" for stop in ws.json("stops.json"))

    report, _ = await report_on(world, {"stops.json": "[oops"}, [visits_every_stop])

    first, second = report.problems
    assert first == "the title is too long"
    assert "stops.json" in second


async def test_a_check_that_raises_ends_the_item_and_the_agent_is_not_asked_again(world):
    @check
    def possible(ws):
        if ws.exists("impossible"):
            raise Reject("the topic does not exist")
        yield f"{1 / 0}"

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write.", until=[possible])

    world.agent("writer", lambda reply: "Done.")
    items = await world.run(pipeline, {"rejects": {"impossible": ""}, "crashes": {}})

    assert (items["rejects"].status, items["rejects"].reason) == ("rejected", "the topic does not exist")
    assert items["crashes"].status == "failed"
    assert "division by zero" in items["crashes"].reason
    assert len(world.replies("writer")) == 2, "one reply for each item"


async def test_bind_sets_an_argument_of_a_check(world):
    @check
    def long_enough(ws, minimum=1, unit="letters"):
        if len(ws.read("draft.md")) < minimum:
            yield f"draft.md needs {minimum} {unit}"

    stricter = long_enough.bind(minimum=9).bind(unit="signs")
    report, _ = await report_on(world, {"draft.md": "Rain."}, [long_enough, stricter])

    assert report.problems == ("draft.md needs 9 signs",)
    with pytest.raises(TypeError, match="maximum"):
        long_enough.bind(maximum=3)


async def test_at_gives_a_check_a_subfolder_that_its_problems_name(world):
    @check(writes="logs/")
    def complete(ws):
        ws.write("logs/complete.log", "Looked.")
        if ws.read("instruction.md") == "":
            yield "instruction.md is empty"
        ws.read("task.toml")

    # The second `at` moves the check as the first left it, so it looks for `task` inside `pack`.
    report, item = await report_on(world, {"pack/task/instruction.md": ""}, [complete.at("task").at("pack")])

    empty, missing = report.problems
    assert empty == "pack/task: instruction.md is empty"
    assert missing.startswith("pack/task: ") and "task.toml" in missing
    assert item.files["pack/task/logs/complete.log"] == "Looked."


async def test_checks_in_a_group_run_at_the_same_time_and_do_not_see_each_others_files(world):
    both_wrote = threading.Barrier(2)

    @check
    def builds(ws, page="one.html"):
        ws.write(page, "")
        both_wrote.wait(5)
        return ws.files()

    report, _ = await report_on(world, {}, [(builds, builds.bind(page="other.html"))])

    assert report.problems == ("one.html", "other.html")


async def test_a_list_of_checks_stops_after_the_first_entry_with_a_problem(world):
    ran = []

    def make(name, *problems):
        def function(ws):
            ran.append(name)
            return list(problems)

        function.__name__ = name
        return check(function)

    checks = [make("cheap"), (make("left", "too short"), make("right")), make("costly", "too vague")]
    report, _ = await report_on(world, {}, checks)

    assert sorted(ran) == ["cheap", "left", "right"]
    assert [(result.name, result.passed) for result in report.results] == [
        ("cheap", True),
        ("left", False),
        ("right", True),
        ("costly", None),
    ]
    assert not report.passed
    assert report.problems == ("too short",)


async def test_only_the_evidence_that_a_check_writes_is_kept(world):
    def tidy(ws):
        ws.write("draft.md", "Changed.")
        ws.write("scratch.txt", "Left behind.")

    @check(writes="logs/")
    def passes(ws):
        tidy(ws)
        ws.write("logs/passes.log", "All good.")
        ws.remove("logs/old.log")

    @check(writes=["logs/", "chart.svg"])
    def fails(ws):
        tidy(ws)
        ws.write("logs/fails.log", "Line 3 is wrong.")
        yield "read logs/fails.log"

    # Both write in `logs/`, and neither brings back what the other changed.
    files = {"draft.md": "Draft.", "logs/passes.log": "From last time.", "logs/old.log": "From last time."}
    _, item = await report_on(world, files, [(passes, fails)])

    assert item.files == {"draft.md": "Draft.", "logs/passes.log": "All good.", "logs/fails.log": "Line 3 is wrong."}


async def test_evidence_reaches_the_agent_and_lands_with_the_loop(world):
    @check(sees="page.md", writes="logs/")
    def spelled_right(ws):
        ws.write("logs/spelling.log", f"looked at {ws.read('page.md')}")
        if "recieve" in ws.read("page.md"):
            yield "a word is misspelled; read logs/spelling.log"

    @check(sees="logs/")
    def was_looked_at(ws):
        if "We receive." not in ws.read("logs/spelling.log"):
            yield "logs/spelling.log is about an earlier page.md"

    @step
    async def pipeline(ws):
        until = [spelled_right, was_looked_at]
        await Agent("writer").work(ws, "Write page.md.", sees="topic.md", writes="page.md", until=until)

    def writer(reply):
        if reply.number == 2:
            assert reply.read("logs/spelling.log") == "looked at We recieve."
            reply.write("logs/spelling.log", "All good.")
        reply.write("page.md", "We recieve." if reply.number == 1 else "We receive.")

    world.agent("writer", writer)
    item = await world.run_one(pipeline, {"topic.md": "Post"})

    assert item.status == "done", item.reason
    assert len(world.replies("writer")) == 2, "a check finds what the one before it wrote"
    assert item.files["page.md"] == "We receive."
    assert item.files["logs/spelling.log"] == "looked at We receive.", "it is the check's file, and not the agent's"


async def test_a_check_that_says_what_it_sees_sees_no_more(world):
    listed = []

    @check(sees=["page.md", "facts/"])
    def lists(ws):
        listed.append((ws.files(), ws.run("ls").stdout.split()))

    @check(sees="page.md")
    def reads_more(ws):
        ws.read("notes.md")

    @step
    async def pipeline(ws):
        await verify(ws, [lists])
        await Agent("writer").work(ws, "Write.", until=[reads_more])

    world.agent("writer", lambda reply: "Done.")
    item = await world.run_one(pipeline, {"page.md": "Page.", "facts/size.md": "9", "notes.md": "Notes."})

    assert listed == [(["facts/size.md", "page.md"], ["facts", "page.md"])]
    assert item.status == "failed", "otherwise a resumed run could reuse a result that is out of date"
    assert "notes.md" in item.reason
    assert len(world.replies("writer")) == 1, "the agent cannot repair it"


async def test_a_report_can_be_saved_as_json_and_can_be_required_to_pass(world):
    @check
    def spelled_right(ws):
        return ["recieve is misspelled"] if "recieve" in ws.read("draft.md") else None

    good, _ = await report_on(world, {"draft.md": "We receive."}, [spelled_right])
    world.out = world.folder / "second"
    bad, _ = await report_on(world, {"draft.md": "We recieve."}, [spelled_right])

    good.require()
    with pytest.raises(Reject) as rejection:
        bad.require()
    assert rejection.value.problems == ("recieve is misspelled",)

    saved = json.loads(json.dumps(bad.as_json()))
    assert saved == {
        "passed": False,
        "results": [
            {"name": "spelled_right", "passed": False, "problems": ["recieve is misspelled"], "scores": None},
        ],
    }


async def test_json_matches_gives_a_problem_for_each_mismatch(world):
    schema = {
        "type": "object",
        "properties": {"title": {"type": "string"}, "year": {"type": "integer"}},
        "required": ["title", "year"],
    }
    files = {"good.json": {"title": "Rain", "year": 1999}, "bad.json": {"title": 5, "year": "soon"}, "cut.json": "{"}
    matches = (json_matches("good.json", schema), json_matches("bad.json", schema), json_matches("cut.json", schema))
    report, _ = await report_on(world, files, [matches])

    good, bad, cut = report.results
    assert good.passed
    assert len(bad.problems) == 2
    assert "title" in bad.problems[0] + bad.problems[1] and "year" in bad.problems[0] + bad.problems[1]
    assert len(cut.problems) == 1 and "cut.json" in cut.problems[0]


@on_fakes
async def test_a_check_that_a_service_lets_down_runs_again_from_the_start(world):
    ran = []

    @check
    async def builds(ws):
        ran.append(await ws.files())
        await ws.write("half.txt", "Half done.")
        async with open_sandbox() as sandbox:
            result = await sandbox.exec("exit 4")
        yield f"the build ended with {result.exit_code}"

    world.command_errors.append(TransientError("the connection was lost"))
    report, _ = await report_on(world, {"page.md": ""}, [builds])

    assert report.problems == ("the build ended with 4",)
    assert ran == [["page.md"], ["page.md"]], "not only the command, and each time with a copy of its own"


@on_fakes
async def test_a_check_can_build_and_run_things_in_a_sandbox_that_is_always_stopped(world):
    @check
    async def builds(ws):
        async with open_sandbox(build=ws.at("site"), network=False, env={"SIZE": "9"}) as sandbox:
            result = await sandbox.exec("bash /site/build.sh")
            if await ws.exists("crash"):
                raise ValueError("a bug")
        yield f"{result.exit_code} {result.stdout}"

    @step
    async def pipeline(ws):
        return (await verify(ws, [builds])).problems

    site = {"site/Dockerfile": "COPY . /site", "site/build.sh": "echo $SIZE; exit 4"}
    unbuildable = {"site/Dockerfile": "COPY nowhere /site"}
    items = await world.run(pipeline, {"works": site, "crashes": {**site, "crash": ""}, "does-not-build": unbuildable})

    assert items["works"].value == ["4 9\n"], items["works"].reason
    assert items["crashes"].status == "failed"
    (problem,) = items["does-not-build"].value
    assert "COPY nowhere" in problem, "the agent has to repair it, so it is a problem with the end of the log"
    assert len(world.sandboxes) == 2
    assert world.open_sandboxes == 0
    spec = world.sandboxes[0].spec
    assert (spec.image, spec.network) == (None, False), "the call says so"
    assert (spec.cpus, spec.lifetime_s) == (1, 600), "the settings say so"
