"""What the core suite does not say about checks: errors in a group, evidence between entries, and unusual checks."""

import asyncio
import functools
import threading
import time

import pytest

from minicomb import (
    CheckResult,
    Reject,
    Workspace,
    WorkspaceBusy,
    check,
    json_matches,
    open_sandbox,
    step,
    unchanged,
    verify,
)
from tests.support.world import write_files


async def test_an_error_in_one_check_of_a_group_stops_the_others(world):
    opened = asyncio.Event()

    @check
    async def builds(ws):
        async with open_sandbox():
            opened.set()
            await asyncio.Event().wait()

    @check
    async def possible(ws):
        await opened.wait()
        raise Reject("there is no such bird")

    @step
    async def pipeline(ws):
        await verify(ws, [(builds, possible)])

    item = await world.run_one(pipeline)

    assert (item.status, item.reason) == ("rejected", "there is no such bird")
    assert (len(world.sandboxes), world.open_sandboxes) == (1, 0)


async def test_checks_that_run_at_the_same_time_do_not_see_each_others_files(world):
    both_wrote = threading.Barrier(2)

    @check
    def builds(ws, page=""):
        ws.write(f"build/{page}", "")
        both_wrote.wait(5)
        return ws.files("build/")

    @step
    async def pipeline(ws):
        return (await verify(ws, [(builds.bind(page="heron.html"), builds.bind(page="owl.html"))])).problems

    item = await world.run_one(pipeline)

    assert item.value == ["build/heron.html", "build/owl.html"], item.reason


async def test_later_entries_see_evidence_but_a_rejection_leaves_none(world):
    @check(keeps="logs/")
    def counted(ws):
        ws.remove("logs/old.log")
        ws.write("logs/new.log", "Three birds.")

    @check
    def possible(ws):
        if ws.exists("hopeless"):
            raise Reject(", ".join(ws.files("logs/")))

    @step
    async def pipeline(ws):
        try:
            await verify(ws, [counted, possible])
        except Reject as rejection:
            assert rejection.reason == "logs/new.log"
        return ws.files("logs/")

    items = await world.run(pipeline, {"fine": {"logs/old.log": ""}, "gives-up": {"logs/old.log": "", "hopeless": ""}})

    assert items["fine"].value == ["logs/new.log"], items["fine"].reason
    assert items["gives-up"].value == ["logs/old.log"], items["gives-up"].reason


async def test_a_check_can_run_others_whose_evidence_stays_with_it(world):
    @check(keeps="logs/")
    def counted(ws):
        ws.write("logs/count.log", "Two birds.")
        yield "there are too few birds"

    @check
    async def complete(ws):
        report = await verify(ws, [counted.at("list")])
        for problem in report.problems:
            yield problem
        yield ws.read("list/logs/count.log")

    @step
    async def pipeline(ws):
        return (await verify(ws, [complete.at("guide")])).problems

    item = await world.run_one(pipeline, {"guide/list/birds.md": ""})

    assert item.value == ["guide: list: there are too few birds", "guide: Two birds."], item.reason
    assert list(item.files) == ["guide/list/birds.md"]


async def test_a_step_cannot_change_a_workspace_that_is_being_checked(world):
    @check
    async def slow(ws):
        await asyncio.Event().wait()

    @step
    async def draft(ws):
        ws.write("draft.md", "Lost?")

    @step
    async def pipeline(ws):
        with pytest.raises(WorkspaceBusy):
            await asyncio.gather(verify(ws, [slow]), draft(ws))

    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason


async def test_a_cancelled_verify_ends_only_when_the_evidence_is_there(world, monkeypatch):
    loop, copying = asyncio.get_running_loop(), asyncio.Event()
    adopt = Workspace.adopt

    def slow_adopt(ws, other, *patterns):
        if "logs/count.log" in patterns:
            loop.call_soon_threadsafe(copying.set)
            time.sleep(0.05)
        adopt(ws, other, *patterns)

    @check(keeps="logs/")
    def counted(ws):
        ws.write("logs/count.log", "Three birds.")

    @step
    async def pipeline(ws):
        checking = asyncio.create_task(verify(ws, [counted]))
        await copying.wait()
        checking.cancel()
        await asyncio.wait([checking])
        return [checking.cancelled(), ws.files()]

    monkeypatch.setattr(Workspace, "adopt", slow_adopt)
    item = await world.run_one(pipeline)

    assert item.value == [True, ["logs/count.log"]], item.reason


async def read(ws, name):
    return ws.read(name)


async def test_an_unreadable_file_is_a_problem_also_in_a_task_group(tmp_path):
    @check
    async def complete(ws):
        yield "the title is too long"
        async with asyncio.TaskGroup() as outer:
            async with asyncio.TaskGroup() as inner:
                inner.create_task(read(ws, "wren.md"))
            outer.create_task(read(ws, "robin.md"))

    title, missing = (await complete.at("guide").judge(Workspace(tmp_path))).problems

    assert title == "guide: the title is too long"
    assert missing.startswith("guide: ") and "wren.md" in missing


async def test_unchanged_notices_links_and_the_executable_bit(tmp_path):
    write_files(tmp_path, {"run.sh": "", "wren.md": "Small.", "robin.md": "Small.", "june.md": "Rain."})
    (tmp_path / "latest.md").symlink_to("june.md")
    ws = Workspace(tmp_path)
    pinned = unchanged(ws, "run.sh", "wren.md", "latest.md")
    assert (await pinned.judge(ws)).passed

    (tmp_path / "run.sh").chmod(0o755)
    (tmp_path / "wren.md").unlink()
    (tmp_path / "wren.md").symlink_to("robin.md")
    ws.write("june.md", "Sun.")

    told = (await pinned.judge(ws)).problems
    assert [problem.split()[0] for problem in told] == ["latest.md", "run.sh", "wren.md"]


class Titled:
    """A check that is not made with `check`."""

    name = "titled"
    keeps = "logs/"

    async def judge(self, ws):
        ws.write("logs/titled.log", "Looked.")
        async with asyncio.TaskGroup() as tasks:
            title = tasks.create_task(read(ws, "title.txt"))
        return CheckResult(self.name, title.result() != "")

    def at(self, folder):
        return self


LONG = "heron " * 1000
KINDS = [f"heron number {n}" for n in range(20)]
MANY = [f"heron {n}" for n in range(999)]


@pytest.mark.parametrize(
    ("value", "schema", "found", "asked"),
    [
        (
            [LONG] * 31,
            {"maxItems": 30},
            "['heron",
            "… is too long (the value has length 31, and the schema says maxItems: 30)",
        ),
        (
            LONG,
            {"maxLength": 10},
            "'heron",
            "… is too long (the value has length 6000, and the schema says maxLength: 10)",
        ),
        (LONG, {"pattern": "^owl"}, "'heron", "(the value has length 6000, and the schema says pattern: '^owl')"),
        ({"bird": LONG}, {"type": "array"}, "{'bird'", "(the value has length 1, and the schema says type: 'array')"),
        (10**300, {"maximum": 5}, "1000", "0… is greater than the maximum of 5 (the schema says maximum: 5)"),
        (
            LONG,
            {"enum": KINDS},
            "'heron",
            f"… is not one of {KINDS} (the value has length 6000, and the schema says enum: {KINDS})",
        ),
        ("owl", {"enum": MANY}, "'owl' is not one of ['heron 0'", "'heron 998']"),
        ("owl", {"const": MANY}, "['heron 0'", "'heron 998'] was expected"),
        (dict.fromkeys(MANY, 1), {"additionalProperties": False}, "Additional properties", "were unexpected)"),
        (LONG, False, "False schema does not allow 'heron", "… (the value has length 6000, and the schema says False)"),
    ],
)
async def test_what_does_not_match_a_schema_is_told_briefly_however_much_it_is(tmp_path, value, schema, found, asked):
    write_files(tmp_path, {"birds.json": {"seen": value}})
    result = await json_matches("birds.json", {"properties": {"seen": schema}}).judge(Workspace(tmp_path))

    [problem] = result.problems
    assert problem.removeprefix("birds.json at $").removeprefix(".seen").startswith(f": {found}")
    assert problem.endswith(asked)
    assert len(problem) < 1300


@pytest.mark.parametrize(
    ("value", "schema", "problem"),
    [
        ([1, 2, 3], {"maxItems": 2}, "[1, 2, 3] is too long"),
        ("owl", {"enum": KINDS}, f"'owl' is not one of {KINDS}"),
        ("owl", {"const": KINDS}, f"{KINDS} was expected"),
        ({"a": LONG}, {"additionalProperties": False}, "Additional properties are not allowed ('a' was unexpected)"),
    ],
)
async def test_a_short_value_and_an_ordinary_rule_are_told_whole(tmp_path, value, schema, problem):
    write_files(tmp_path, {"birds.json": {"seen": value}})
    result = await json_matches("birds.json", {"properties": {"seen": schema}}).judge(Workspace(tmp_path))
    assert result.problems == (f"birds.json at $.seen: {problem}",)


@pytest.mark.parametrize(
    ("schemas", "why"),
    [
        ([{"type": "array"}, {"type": "null"}], "… is not valid under any of the given schemas"),
        ([{"type": "string"}, {"minLength": 9}], "… is valid under each of {'minLength': 9}, {'type': 'string'}"),
    ],
)
async def test_whether_a_long_value_matches_none_or_several_of_the_schemas_is_told(tmp_path, schemas, why):
    """The first needs another value, and the second a value or a schema that is more exact."""
    write_files(tmp_path, {"birds.json": {"seen": LONG}})
    result = await json_matches("birds.json", {"properties": {"seen": {"oneOf": schemas}}}).judge(Workspace(tmp_path))
    [problem] = result.problems
    assert why in problem


async def test_a_class_can_be_a_check_with_evidence_and_unreadable_files(world):
    @step
    async def pipeline(ws):
        return (await verify(ws, [Titled()])).problems

    item = await world.run_one(pipeline)

    (problem,) = item.value
    assert "title.txt" in problem
    assert item.files == {"logs/titled.log": "Looked."}


def test_the_fields_of_a_result_keep_their_order():
    """A check of someone's own may give them by position, so a new field goes last."""
    result = CheckResult("titled", False, ("no title",), {"clear": 1}, {"clear": "It has none."}, "Look at june.md.")

    assert (result.scores, result.reasons, result.note) == ({"clear": 1}, {"clear": "It has none."}, "Look at june.md.")


async def test_an_async_check_may_be_wrapped_by_a_plain_function(tmp_path):
    async def short(ws):
        return "draft.md is too long"

    @check
    @functools.wraps(short)
    def wrapped(ws):
        return short(ws)

    assert (await wrapped.judge(Workspace(tmp_path))).problems == ("draft.md is too long",)


@pytest.mark.parametrize("answer", [False, (True, "draft.md is too long")])
async def test_an_answer_that_is_not_text_is_an_error_and_not_a_problem(tmp_path, answer):
    @check
    def short(ws):
        return answer

    with pytest.raises(TypeError):
        await short.judge(Workspace(tmp_path))
