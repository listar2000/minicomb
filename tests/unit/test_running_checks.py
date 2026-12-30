"""What the core suite does not say about checks: errors in a group, evidence between entries, and unusual checks."""

import asyncio
import functools
import subprocess
import sys
import threading

import pytest

from minicomb import (
    Agent,
    Check,
    CheckResult,
    MinicombError,
    Reject,
    check,
    json_matches,
    open_sandbox,
    step,
    verify,
)
from tests.support.world import World


async def judged(world: World, check: Check, files=None) -> CheckResult:
    """What a check finds in these files."""
    results = []

    @step
    async def pipeline(ws):
        results.append(await check.judge(ws))

    item = await world.run_one(pipeline, files)
    assert item.status == "done", item.reason
    return results[0]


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


def test_a_check_is_named_after_the_short_values_that_it_is_bound_to():
    @check
    def has_images(ws, page, minimum=1, before=""):
        pass

    owl = has_images.bind(page="owl.md", before="A long text. " * 9)
    names = [each.name for each in (has_images, owl, owl.bind(minimum=3), json_matches("owl.json", {}))]
    assert names == ["has_images", "has_images(owl.md)", "has_images(owl.md, 3)", "json_matches(owl.json)"]


async def test_later_entries_see_evidence_but_a_rejection_leaves_none(world):
    @check(writes="logs/")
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
        return await ws.files("logs/")

    items = await world.run(pipeline, {"fine": {"logs/old.log": ""}, "gives-up": {"logs/old.log": "", "hopeless": ""}})

    assert items["fine"].value == ["logs/new.log"], items["fine"].reason
    assert items["gives-up"].value == ["logs/old.log"], items["gives-up"].reason


async def test_a_check_can_run_others_whose_evidence_stays_with_it(world):
    @check(writes="logs/")
    def counted(ws):
        ws.write("logs/count.log", "Two birds.")
        yield "there are too few birds"

    @check
    async def complete(ws):
        report = await verify(ws, [counted.at("list")])
        for problem in report.problems:
            yield problem
        yield await ws.read("list/logs/count.log")

    @step
    async def pipeline(ws):
        return (await verify(ws, [complete.at("guide")])).problems

    item = await world.run_one(pipeline, {"guide/list/birds.md": ""})

    assert item.value == ["guide: list: there are too few birds", "guide: Two birds."], item.reason
    assert list(item.files) == ["guide/list/birds.md"]


async def test_what_is_written_after_the_end_of_a_check_is_refused(world):
    kept = []

    @check(writes="found.md")
    async def finds(ws):
        kept.append(ws)
        await ws.write("found.md", "Two birds.")

    @step
    async def pipeline(ws):
        await verify(ws, [finds])
        with pytest.raises(MinicombError, match="has ended"):
            await kept[0].write("found.md", "Three birds.")
        return await ws.read("found.md")

    item = await world.run_one(pipeline)
    assert item.value == "Two birds.", item.reason


async def test_an_unreadable_file_is_a_problem_also_in_a_task_group(world):
    @check
    async def complete(ws):
        yield "the title is too long"
        async with asyncio.TaskGroup() as outer:
            async with asyncio.TaskGroup() as inner:
                inner.create_task(ws.read("wren.md"))
            outer.create_task(ws.read("robin.md"))

    title, missing = (await judged(world, complete.at("guide"))).problems

    assert title == "guide: the title is too long"
    assert missing.startswith("guide: ") and "wren.md" in missing


class Titled:
    """A check that is not made with `check`."""

    name = "titled"
    writes = "logs/"

    async def judge(self, ws):
        await ws.write("logs/titled.log", "Looked.")
        async with asyncio.TaskGroup() as tasks:
            title = tasks.create_task(ws.read("title.txt"))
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
async def test_what_does_not_match_a_schema_is_told_briefly_however_much_it_is(world, value, schema, found, asked):
    matches = json_matches("birds.json", {"properties": {"seen": schema}})
    result = await judged(world, matches, {"birds.json": {"seen": value}})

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
async def test_a_short_value_and_an_ordinary_rule_are_told_whole(world, value, schema, problem):
    matches = json_matches("birds.json", {"properties": {"seen": schema}})
    result = await judged(world, matches, {"birds.json": {"seen": value}})
    assert result.problems == (f"birds.json at $.seen: {problem}",)


@pytest.mark.parametrize(
    ("schemas", "why"),
    [
        ([{"type": "array"}, {"type": "null"}], "… is not valid under any of the given schemas"),
        ([{"type": "string"}, {"minLength": 9}], "… is valid under each of {'minLength': 9}, {'type': 'string'}"),
    ],
)
async def test_whether_a_long_value_matches_none_or_several_of_the_schemas_is_told(world, schemas, why):
    """The first needs another value, and the second a value or a schema that is more exact."""
    matches = json_matches("birds.json", {"properties": {"seen": {"oneOf": schemas}}})
    result = await judged(world, matches, {"birds.json": {"seen": LONG}})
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


async def test_an_async_check_may_be_wrapped_by_a_plain_function(world):
    async def short(ws):
        return "draft.md is too long"

    @check
    @functools.wraps(short)
    def wrapped(ws):
        return short(ws)

    assert (await judged(world, wrapped)).problems == ("draft.md is too long",)


@pytest.mark.parametrize("answer", [False, (True, "draft.md is too long")])
async def test_an_answer_that_is_not_text_is_an_error_and_not_a_problem(world, answer):
    @check
    def short(ws):
        return answer

    @step
    async def pipeline(ws):
        with pytest.raises(TypeError):
            await verify(ws, [short])

    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason


async def test_many_checks_at_once_that_wait_for_files_do_not_wait_for_each_other(world):
    """The files are read in a few threads that are shared, and checks that took them all would wait for ever."""
    everyone_reads = threading.Barrier(100)

    @check
    def short(ws, page=0):
        everyone_reads.wait(20)
        if len(ws.read("page.md")) > 9:
            yield f"page.md is too long for {page}"

    @step
    async def pipeline(ws):
        return len((await verify(ws, [tuple(short.bind(page=n) for n in range(100))])).problems)

    item = await world.run_one(pipeline, {"page.md": "Herons wade."})

    assert item.value == 100, item.reason


async def test_a_file_with_not_a_number_is_not_json(world):
    limits = {"type": "object", "properties": {"score": {"type": "number", "maximum": 5}}}

    assert not (await judged(world, json_matches("score.json", limits), {"score.json": '{"score": NaN}'})).passed


@pytest.mark.parametrize("look", [lambda ws: ws.at("drafts").files(), lambda ws: ws.files("drafts/*.md")])
async def test_a_check_that_looks_into_a_folder_that_it_does_not_see_is_an_error(world, look):
    @check(sees="page.md")
    def no_drafts(ws):
        for name in look(ws):
            yield f"{name} is a draft"

    @step
    async def pipeline(ws):
        await verify(ws, [no_drafts])

    item = await world.run_one(pipeline, {"page.md": "Herons wade.", "drafts/one.md": "Herons."})

    assert item.status == "failed" and "`sees`" in item.reason


@check(sees="page.md")
def fits_the_outline(ws):
    ws.read("page.md")


@pytest.mark.parametrize(
    "look",
    [
        lambda ws: verify(ws, [fits_the_outline]),
        lambda ws: Agent("editor").work(ws, "Compare them.", sees=["page.md", "outline.md"], writes=()),
    ],
    ids=["check", "agent"],
)
async def test_what_sees_more_than_the_check_around_it_is_an_error_and_not_a_problem(world, look):
    @check(sees="outline.md")
    async def good(ws):
        await look(ws)

    @step
    async def pipeline(ws):
        await verify(ws, [good])

    world.agent("editor", [])
    item = await world.run_one(pipeline, {"page.md": "Herons wade.", "outline.md": "Birds."})

    assert item.status == "failed" and "`sees`" in item.reason


async def test_a_check_can_compare_with_a_version_that_bind_gave_it(world):
    @check
    def longer(ws, before=None):
        if len(ws.read("page.md")) <= len(before.read("page.md")):
            yield "page.md did not get longer"

    @step
    async def pipeline(ws):
        return (await verify(ws, [longer.bind(before=ws.version)])).problems

    item = await world.run_one(pipeline, {"page.md": "Herons wade."})

    assert item.value == ["page.md did not get longer"], item.reason


@pytest.mark.parametrize("nothing", ["", " \n"])
async def test_a_check_that_answers_with_an_empty_text_is_an_error(world, nothing):
    """No agent can solve a problem without words."""

    @check
    def short(ws):
        return nothing

    @step
    async def pipeline(ws):
        await verify(ws, [short])

    item = await world.run_one(pipeline)

    assert item.status == "failed" and "empty text" in item.reason


async def test_a_check_may_ask_for_what_its_own_command_did_not_make(world):
    """`app` was never in the workspace, so the check reads no more than it says that it sees."""

    @check(sees="source.txt")
    def builds(ws):
        ws.run("grep -q app source.txt && cp source.txt app", writes="app")
        if not ws.exists("app"):
            yield "source.txt builds no app"

    @step
    async def pipeline(ws):
        return (await verify(ws, [builds])).problems

    item = await world.run_one(pipeline, {"source.txt": "nothing"})

    assert item.value == ["source.txt builds no app"], item.reason


def test_a_check_that_hangs_does_not_keep_the_command_from_ending(tmp_path):
    (tmp_path / "items/heron").mkdir(parents=True)
    (tmp_path / "minicomb.toml").write_text("[run]\nitem_timeout_s = 0.1\n")
    (tmp_path / "pipeline.py").write_text("""\
import time
from minicomb import check, step, verify

@check
def hangs(ws):
    time.sleep(15)
    open("ended", "w")

@step
async def pipeline(ws):
    await verify(ws, [hangs])
""")
    entry = [sys.executable, "-c", "from minicomb.cli import entry; entry()"]
    command = [*entry, "run", "pipeline.py:pipeline", "items", "--out", "out"]

    ran = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)

    assert "1 failed" in ran.stdout and not (tmp_path / "ended").exists(), ran


async def test_a_check_that_takes_the_next_of_nothing_fails_the_item_with_its_own_line(world):
    """`next(...)` for the line that has a title is an easy slip. Any other error names the check."""

    @check
    def has_title(ws):
        title = next(line for line in ws.read("page.md").splitlines() if line.startswith("# "))
        return f"{title} is too long" if len(title) > 80 else None

    @step
    async def pipeline(ws):
        await verify(ws, [has_title])

    item = await world.run_one(pipeline, {"page.md": "Herons wade."})

    assert item.status == "failed" and "in has_title" in item.reason, item.reason
