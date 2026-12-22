"""Checks: how one is written, what it may do, how a list of them runs, and `verify`."""

import asyncio
import json
import threading

import pytest

from minicomb import Agent, Reject, TransientError, check, json_matches, open_sandbox, step, unchanged, verify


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
        if ws.exists("missing.md"):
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
    def cites_sources(ws):
        yield "the title is too long"
        yield from (f"{source} is not cited" for source in ws.json("sources.json"))

    report, _ = await report_on(world, {"sources.json": "[oops"}, [cites_sources])

    first, second = report.problems
    assert first == "the title is too long"
    assert "sources.json" in second


async def test_a_check_that_raises_ends_the_item_and_the_agent_is_not_asked_again(world):
    @check
    def possible(ws):
        if ws.exists("impossible"):
            raise Reject("the topic does not exist")
        yield f"{1 / 0}"

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write.", until=[possible])

    world.agent("writer", lambda turn: "Done.")
    items = await world.run(pipeline, {"rejects": {"impossible": ""}, "crashes": {}})

    assert (items["rejects"].status, items["rejects"].reason) == ("rejected", "the topic does not exist")
    assert items["crashes"].status == "failed"
    assert "division by zero" in items["crashes"].reason
    assert len(world.turns("writer")) == 2, "one turn for each item"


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
    @check(keeps="logs/")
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


async def test_checks_in_a_group_run_at_the_same_time(world):
    both_started = threading.Barrier(2)

    @check
    def one(ws):
        both_started.wait(5)

    @check
    def other(ws):
        both_started.wait(5)

    report, _ = await report_on(world, {}, [(one, other)])

    assert report.passed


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


async def test_only_the_evidence_a_check_declares_is_kept(world):
    def tidy(ws):
        ws.write("draft.md", "Changed.")
        ws.write("scratch.txt", "Left behind.")

    @check(keeps="logs/")
    def passes(ws):
        tidy(ws)
        ws.write("logs/passes.log", "All good.")
        ws.remove("logs/old.log")

    @check(keeps=["logs/", "chart.svg"])
    def fails(ws):
        tidy(ws)
        ws.write("logs/fails.log", "Line 3 is wrong.")
        yield "read logs/fails.log"

    # Both keep `logs/`, and neither brings back what the other changed.
    files = {"draft.md": "Draft.", "logs/passes.log": "From last time.", "logs/old.log": "From last time."}
    _, item = await report_on(world, files, [(passes, fails)])

    assert item.files == {"draft.md": "Draft.", "logs/passes.log": "All good.", "logs/fails.log": "Line 3 is wrong."}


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


async def test_unchanged_finds_every_edit_addition_and_removal(world):
    reports = []

    @step
    async def pipeline(ws):
        pinned = unchanged(ws, "seed/")
        ws.write("draft.md", "This may change.")
        reports.append(await verify(ws, [pinned]))
        ws.write("seed/edited.txt", "New.")
        ws.write("seed/added.txt", "New.")
        ws.remove("seed/removed.txt")
        reports.append(await verify(ws, [pinned]))

    await world.run_one(pipeline, {"seed/edited.txt": "", "seed/removed.txt": "", "seed/kept.txt": "", "draft.md": ""})

    before, after = reports
    assert before.passed
    told = "\n".join(after.problems)
    assert all(f"seed/{name}.txt" in told for name in ["edited", "added", "removed"])
    assert "kept.txt" not in told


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


async def test_a_check_that_a_service_lets_down_runs_again_from_the_start(world):
    ran = []

    @check
    async def builds(ws):
        ran.append(ws.files())
        ws.write("half.txt", "Half done.")
        async with open_sandbox() as sandbox:
            result = await sandbox.exec("exit 4")
        yield f"the build ended with {result.exit_code}"

    world.command_errors.append(TransientError("the connection was lost"))
    report, _ = await report_on(world, {"page.md": ""}, [builds])

    assert report.problems == ("the build ended with 4",)
    assert ran == [["page.md"], ["page.md"]], "not only the command, and each time with a copy of its own"


async def test_a_check_can_build_and_run_things_in_a_sandbox_that_is_always_stopped(world):
    @check
    async def builds(ws):
        async with open_sandbox(build=ws.at("recipe"), network=False, env={"SIZE": "9"}) as sandbox:
            result = await sandbox.exec("bash /recipe/build.sh")
            if ws.exists("crash"):
                raise ValueError("a bug")
        yield f"{result.exit_code} {result.stdout}"

    @step
    async def pipeline(ws):
        return (await verify(ws, [builds])).problems

    recipe = {"recipe/Dockerfile": "COPY . /recipe", "recipe/build.sh": "echo $SIZE; exit 4"}
    unbuildable = {"recipe/Dockerfile": "COPY nowhere /recipe"}
    items = await world.run(
        pipeline, {"works": recipe, "crashes": {**recipe, "crash": ""}, "does-not-build": unbuildable}
    )

    assert items["works"].value == ["4 9\n"], items["works"].reason
    assert items["crashes"].status == "failed"
    (problem,) = items["does-not-build"].value
    assert "COPY nowhere" in problem, "the agent has to repair it, so it is a problem with the end of the log"
    assert len(world.sandboxes) == 2
    assert world.open_sandboxes == 0
    spec = world.sandboxes[0].spec
    assert (spec.image, spec.network) == (None, False), "the call says so"
    assert (spec.cpus, spec.lifetime_s) == (1, 600), "the settings say so"
