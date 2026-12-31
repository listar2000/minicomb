"""What the core suite does not say about checks: what they may be made of, their threads, and long mismatches."""

import asyncio
import subprocess
import sys
import threading

import pytest

from minicomb import Agent, Check, CheckResult, MinicombError, Reject, check, json_matches, open_sandbox, step, verify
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


def test_a_check_is_named_after_the_short_values_that_it_is_bound_to():
    @check
    def has_images(ws, page, minimum=1, before=""):
        pass

    owl = has_images.bind(page="owl.md", before="A long text. " * 9)
    names = [each.name for each in (has_images, owl, owl.bind(minimum=3), json_matches("owl.json", {}))]
    assert names == ["has_images", "has_images(owl.md)", "has_images(owl.md, 3)", "json_matches(owl.json)"]


async def test_an_unreadable_file_is_a_problem_also_in_a_task_group(world):
    @check
    async def complete(ws):
        yield "the title is too long"
        async with asyncio.TaskGroup() as group:
            group.create_task(ws.read("wren.md"))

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
    ("value", "schema", "told"),
    [
        ([1, 2, 3], {"maxItems": 2}, ["[1, 2, 3] is too long"]),
        ([LONG] * 31, {"maxItems": 30}, ["['heron", "… is too long", "length 31", "maxItems: 30"]),
        (LONG, {"enum": KINDS}, ["'heron", f"… is not one of {KINDS}", "length 6000"]),
        ("owl", {"enum": MANY}, ["'owl' is not one of ['heron 0'", "'heron 998']"]),
        (dict.fromkeys(MANY, 1), {"additionalProperties": False}, ["Additional properties", "were unexpected"]),
        (LONG, {"oneOf": [{"type": "string"}, {"minLength": 9}]}, ["… is valid under each of {'minLength': 9}"]),
    ],
    ids=["short", "long list", "long text", "long rule", "many names", "several schemas"],
)
async def test_what_does_not_match_a_schema_is_told_briefly_however_much_it_is(world, value, schema, told):
    matches = json_matches("birds.json", {"properties": {"seen": schema}})
    result = await judged(world, matches, {"birds.json": {"seen": value}})

    [problem] = result.problems
    assert problem.startswith("birds.json at $.seen")
    assert [part for part in told if part not in problem] == []
    assert len(problem) < 1300


async def test_a_class_can_be_a_check_with_evidence_and_unreadable_files(world):
    @step
    async def pipeline(ws):
        return (await verify(ws, [Titled()])).problems

    item = await world.run_one(pipeline)

    (problem,) = item.value
    assert "title.txt" in problem
    assert item.files == {"logs/titled.log": "Looked."}


@pytest.mark.parametrize("answer", [False, (True, "draft.md is too long"), " \n"])
async def test_an_answer_that_names_no_problem_is_an_error(world, answer):
    @check
    def short(ws):
        return answer

    @step
    async def pipeline(ws):
        await verify(ws, [short])

    assert (await world.run_one(pipeline)).status == "failed"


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


async def test_a_file_with_not_a_number_is_not_json(world):
    limits = {"type": "object", "properties": {"score": {"type": "number", "maximum": 5}}}

    assert not (await judged(world, json_matches("score.json", limits), {"score.json": '{"score": NaN}'})).passed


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

    assert "Failed  1\n" in ran.stdout and not (tmp_path / "ended").exists(), ran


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
