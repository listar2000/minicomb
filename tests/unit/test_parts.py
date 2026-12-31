"""The parts of an item's work, as its page and that of an attempt show them."""

import asyncio
import json
import re
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from rich.text import Text

from minicomb import LLM, Agent, CheckResult, Reject, Rubric, TransientError, check, step, verify
from minicomb.cli import main
from minicomb.cli.item_page import item_page, live_item_page, part_page
from minicomb.engine.record.events import Event, ItemState, fold
from minicomb.engine.record.parts import Part, Parts
from minicomb.engine.record.record import Record
from minicomb.harbor import solve
from tests.support.world import World, queued, score


@check
def is_long(ws):
    if len(ws.read("page.md")) < 20:
        yield "page.md is too short"


@dataclass(frozen=True)
class Warm:
    """A check of one's own that gives points, and whose problem does not name them."""

    name: str = "is_warm"

    async def judge(self, ws):
        return CheckResult(self.name, False, ("it is cold",), scores={"degrees": 3})

    def at(self, folder):
        return self


def parts_of(world: World) -> list[Part]:
    return Parts("item", Record(world.out).events()).parts


def did(part: Part) -> list[tuple[str, list[tuple[str, str]]]]:
    return [(reply.agent, [(each.kind, each.text) for each in reply.did]) for reply in part.replies]


def told(part: Part) -> tuple[Any, ...]:
    return part.number, part.step, part.agent, f"{part.attempt}/{part.attempts}", part.passed, part.outcome


def plain(lines: list[Text]) -> str:
    return "\n".join(line.plain for line in lines)


async def test_every_reply_loop_verify_and_solve_is_a_part_and_so_is_a_step_with_none_of_them(world):
    quality = Rubric(LLM("judge"), {"clear": "It is clear.", "true": "It is true."}, points=5, minimum_each=4)

    @step
    async def prepare(ws):
        await ws.write("topic.md", "rain")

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

    def writer(reply):
        reply.write("page.md", "Rain." if reply.number == 1 else "Rain falls from the clouds.")
        return f"Reply {reply.number}"

    quote = ("page.md", "Rain")
    verdicts = [{"clear": score(n, quote, why=f"Fog {n}."), "true": score(5, quote, why="Yes.")} for n in (2, 4)]
    world.agent("writer", writer)
    world.llm("judge", verdicts)
    world.llm("editor", ['{\n  "title": "On rain"\n}'])
    world.agent("solver")
    world.trials(lambda trial: trial.number - 1)
    await world.run_one(pipeline)

    events = Record(world.out).events()
    parts = Parts("item", events).parts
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
    assert [reply.agent for reply in parts[2].replies] == ["writer", "judge"]
    assert sum(part.tokens for part in parts) == item.tokens
    assert sum(part.cost_usd for part in parts) == pytest.approx(item.cost_usd)

    page = re.sub(r" +(0:0\d.*)?\n", "\n", plain(item_page(item, parts, 0, 120)) + "\n")
    assert (
        page.partition("\n\n")[2]
        == """\
prepare
  ✓      code

draft
  ✗  1   writer 1/3
         is_long   page.md is too short
  ✗  2   writer 2/3
         clear 2 of 5
  ✓  3   writer 3/3

pipeline
  ✓  4   editor
  ✓  5   checks
  ✓  6   solver
         1 of 2 trials passed
"""
    )

    second = plain(part_page(item, parts[2], 0, 100))
    assert "Reply 2" in second
    assert '"points"' not in second, "the page says what the verdict means instead"
    assert second.partition("\n\n")[2].startswith("""\
  check     points   needs
✓ is_long
✗ clear     2 of 5       4
✓ true      5 of 5

clear  2 of 5
  Fog 2.

  quoted   page.md: "Rain"
  scale    It is clear.

true  5 of 5
  Yes.
""")


async def test_calls_that_run_at_once_in_a_step_keep_apart(world):
    @check
    def is_there(ws):
        if not ws.exists("page.md"):
            yield "there is no page"

    def rubric(criterion):
        return Rubric(LLM("judge"), {criterion: f"It is {criterion}."})

    @step
    async def pipeline(ws):
        page = ws.fork()
        await page.write("page.md", "Rain.")
        await asyncio.gather(verify(ws, [is_there]), verify(page, [is_there]))
        await asyncio.gather(*(LLM("editor").ask(title) for title in ("Rain", "Wind", "Snow")))
        await asyncio.gather(*(solve(fork, Agent("solver"), times=2) for fork in (ws.fork(), page)))
        await verify(page, [(rubric("clear"), rubric("true"))])

    async def editor(request):
        await asyncio.sleep(0.01 if "Rain" in str(request) else 0)
        return next(title for title in ("Rain", "Wind", "Snow") if title in str(request)).upper()

    async def judge(request):
        criterion = "clear" if "It is clear." in str(request) else "true"
        await asyncio.sleep(0.01 if criterion == "clear" else 0)
        return {criterion: score(1, ("page.md", "Rain"))}

    world.llm("editor", editor)
    world.llm("judge", judge)
    world.agent("solver")
    world.trials(lambda trial: trial.number % 2)
    await world.run_one(pipeline)

    parts = parts_of(world)
    assert sorted((part.passed, part.problems) for part in parts[:2]) == [(False, ("there is no page",)), (True, ())]
    assert [did(part) for part in parts[2:5]] == [[("editor", [("text", said)])] for said in ("RAIN", "WIND", "SNOW")]
    assert len({part.tokens for part in parts[2:5]}) == 1, "each has only its own"
    assert [part.replies[0].told for part in parts[5:7]] == ["1 of 2 trials passed"] * 2
    assert sorted([*json.loads(text)] for _, [(_, text)] in did(parts[7])) == [["clear"], ["true"]]
    assert all(part.ended_at for part in parts)


async def test_each_problem_stands_with_the_check_that_found_it(world, capsys):
    @check
    def has_title(ws):
        yield "there is no page"

    @check
    def has_date(ws):
        yield "there is no page"

    style = Rubric(LLM("judge"), {"style: clear": "It is.", "clear": "It is."}, points=5, minimum_each=4)

    @step
    async def pipeline(ws):
        report = await verify(ws, [(has_title, has_date, Warm(), style.at("rubric gives points"))])
        raise Reject("published too soon", problems=[*report.problems, "and nobody saw it"])

    quote = ("page.md", "Rain")
    world.llm("judge", [{"style: clear": score(5, quote), "clear": score(2, quote)}])
    await world.run_one(pipeline, {"rubric gives points/page.md": "Rain."})

    def show(*arguments: str) -> str:
        assert main(["show", *arguments, "--records", str(world.records)]) == 0
        return capsys.readouterr().out

    item = show("item")
    assert re.search(r"has_title +there is no page\n +has_date +there is no page\n +is_warm +it is cold\n", item)
    assert "rubric gives points: clear 2 of 5" in item
    assert re.search(r"  reason +published too soon\n +and nobody saw it\n", item)
    checks = show("item", "1").partition("\n\n")[2].partition("\n\n")[0].splitlines()[1:]
    assert [" ".join(line.split()) for line in checks] == [
        "✗ has_title",
        "✗ has_date",
        "✗ is_warm",
        "· degrees 3",
        "✓ rubric gives points: style: clear 5 of 5",
        "✗ rubric gives points: clear 2 of 5 4",
    ]


async def test_each_version_stands_with_what_made_it(world, capsys):
    @check(writes="*.log")
    async def logs(ws):
        await ws.write("a.log", "Fine.")

    @check(writes="*.txt")
    async def notes(ws):
        await ws.write("b.txt", "Fine.")

    @step
    async def pipeline(ws):
        await ws.write("one.md", "Rain.")
        saved = [ws.version]
        await ws.write("two.md", "Rain.")
        saved.append(ws.version)
        await ws.run("echo Rain. > three.md", writes="three.md")
        await Agent("writer").work(ws, "Write page.md.", until=[(logs, notes)])

    world.agent("writer", lambda reply: reply.write("page.md", "Rain."))
    await world.run_one(pipeline)
    assert main(["show", "item", "--records", str(world.records)]) == 0
    page = capsys.readouterr().out
    made = re.findall(r"(\w+)(?: +\d:\d\d)?(?: +\$\S+)? +\+ (\S+)", page)
    assert made[:4] == [("code", "one.md"), ("code", "two.md"), ("command", "three.md"), ("writer", "page.md")]
    assert sorted(made[4:]) == [("checks", "a.log"), ("checks", "b.txt")]
    assert main(["show", "item", "1", "--records", str(world.records)]) == 0
    assert len(re.findall(r"^  version ", capsys.readouterr().out, re.MULTILINE)) == 3


async def test_what_a_command_and_the_code_after_it_changed_stands_in_that_order(world, capsys):
    @step
    async def pipeline(ws):
        await ws.run("echo Rain. > build.txt", writes="build.txt")
        await ws.write("build.txt", "Sun.")

    await world.run_one(pipeline)
    assert main(["show", "item", "--records", str(world.records)]) == 0
    assert re.findall(r"(\w+)(?: +\d:\d\d)? +([+~]) build.txt", capsys.readouterr().out) == [
        ("command", "+"),
        ("code", "~"),
    ]


async def test_a_part_that_failed_says_so_and_why(world):
    @check
    def cannot(ws):
        raise Reject("too shy")

    @step
    async def pipeline(ws):
        for attempt in (
            lambda: LLM("editor").ask("A title?"),
            lambda: Agent("writer").work(ws, "Write page.md.", until=[is_long]),
            lambda: verify(ws, [cannot]),
            lambda: solve(ws, Agent("solver"), times=1),
            lambda: Agent("writer").work(ws, "Write page.md.", until=[is_long]),
        ):
            with suppress(Exception):
                await attempt()
        await LLM("editor").ask("And now?")

    def writer(reply):
        if len(world.replies("writer")) == 1:
            raise OSError("no such disk")
        reply.write("page.md", "Rain falls from the clouds.")

    world.limits = {"retries": 0}
    world.llm("editor", [TransientError("the service is down"), "On rain"])
    world.agent("writer", writer)
    world.agent("solver")
    world.trials(lambda trial: None)
    item = await world.run_one(pipeline)
    assert item.status == "done", item.reason

    parts = parts_of(world)
    assert [(part.outcome, part.passed) for part in parts] == [
        ("failed", None),
        ("failed", None),
        ("rejected", None),
        ("failed", None),
        ("", True),
        ("", None),
    ]
    page = plain(item_page(ItemState("item", "done"), parts, 0, 200))
    assert re.search(r"\n  !  1   editor 1 .*\n +failed: the service is down\n", page)
    assert re.search(r"\n  !  2   writer 1, 1/3 .*\n +failed: OSError: no such disk\n", page)
    assert re.search(r"\n  ✗  3   checks .*\n +rejected: too shy\n", page)
    assert re.search(r"\n  !  4   solver .*\n.*\n +failed: only 0 of 1 trials .*\n  ✓  5   writer 2 ", page)
    assert "It was rejected: too shy" in plain(part_page(ItemState("item"), parts[2], 0, 100))


async def test_a_reply_that_was_retried_or_ran_out_of_time_says_so(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.")

    async def writer(reply):
        if len(world.replies("writer")) == 1:
            raise TransientError("the line is busy")
        await asyncio.Event().wait()

    world.agent("writer", writer, reply_timeout_s=1)
    await world.run_one(pipeline)

    reply = parts_of(world)[0].replies[0]
    assert reply.did[0].kind == "retry" and reply.did[0].text.endswith("the line is busy")
    assert reply.error == "The reply took longer than 1 seconds, so it was stopped."


async def test_the_pages_say_where_the_last_files_are_and_the_sessions_of_each_attempt(world, capsys):
    topics = ["rain", "fog"]

    @step
    async def pipeline(ws):
        await ws.write("topic.md", topics.pop(0))
        await Agent("writer").work(ws, "Write page.md.", until=[is_long], attempts=2)

    world.agent("writer", lambda reply: reply.write("page.md", f"Rain {reply.number}."))
    await world.run_one(pipeline)
    await world.run_one(pipeline, rejected=True)

    def named(what: str, *attempt: str) -> str:
        assert main(["show", "item", *attempt, "--records", str(world.records)]) == 0
        [folder] = re.findall(f"^  {what} +(.*?)/?\n", capsys.readouterr().out, re.MULTILINE)
        return folder

    assert (Path(named("last attempt")) / "page.md").read_text() == "Rain 2."
    sessions = [named("sessions", number) for number in ("1", "2", "3", "4")]
    assert sessions[0] == sessions[1] != sessions[2] == sessions[3]
    assert main(["show", "item", "5", "--records", str(world.records)]) == 2
    assert "item has no attempt 5; the last is 4" in capsys.readouterr().err


async def test_the_page_of_an_attempt_says_which_model_worked_and_where_all_that_is_kept_of_it_is(world, capsys):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write about rain.", until=[is_long])
        await LLM("editor").ask("A title?")
        await solve(ws, Agent("solver"), times=1)

    world.agent("writer", lambda reply: reply.write("page.md", "Rain falls from the clouds."))
    world.agent("solver")
    world.llm("editor", ["On rain"])
    world.trials(lambda trial: 1)
    await world.run_one(pipeline)

    def show(number: str) -> tuple[str, dict[str, Path]]:
        assert main(["show", "item", number, "--records", str(world.records)]) == 0
        page = capsys.readouterr().out
        return page, {name: Path(path) for name, path in re.findall(r"^  (\w+) +(/.+)$", page, re.MULTILINE)}

    attempt, kept = show("1")
    assert re.search(r"\nwriter   1   0:0\d\n", attempt), "its model is writer/1"
    assert re.match(r"\n✓ item   attempt 1 of 3 in pipeline   0:0\d   \$0.0", attempt)
    assert kept.keys() == {"messages", "sessions"}
    assert "Write about rain." in kept["messages"].read_text()
    assert show("3")[1]["service"].is_dir()


def events_of(*happened: tuple[Any, ...]) -> list[Event]:
    """One a second, in the step `pipe/draft` of the item `a`, or in none if it is about the item."""
    events = []
    for at, (kind, data) in enumerate(happened, start=1):
        events.append(Event(kind, at, "a", None if kind.startswith("item_") else "pipe/draft", data))
    return events


RUN = ("item_queued", queued("a")[0].data)
ATTEMPT = {"attempts": 3, "agent": "writer"}
BEGUN = [("item_started", {}), ("step_started", {}), ("attempt_started", {"attempt": 1, **ATTEMPT})]
REPLY = ("reply_started", {"agent": "writer", "model": "some/model"})


def test_an_attempt_that_was_cut_off_did_not_fail_and_the_next_run_goes_on():
    end = [("step_ended", {"outcome": "failed"}), ("item_stopped", {"how": "stopped"})]
    again = [("item_started", {}), ("step_started", {}), ("attempt_started", {"attempt": 2, **ATTEMPT})]
    found = ("checks_ended", {"passed": True, "problems": [], "results": []})
    parts = Parts("a", events_of(RUN, *BEGUN, *end, RUN, *again, found)).parts

    assert [(part.number, part.run, part.attempt, part.outcome) for part in parts] == [
        (1, 1, 1, "stopped"),
        (2, 2, 2, ""),
    ]
    assert parts[0].ended_at == 5, "not when the next run began"

    item = ItemState("a", "done", started_at=1, ended_at=9)
    assert (
        plain(item_page(item, parts, 0, 100)).partition("\n\n")[2]
        == """\
draft
  ·  1   writer 1/3   0:01
         stopped

draft  started again
  ✓  2   writer       0:01"""
    )


def test_the_rows_of_an_item_name_as_many_files_as_the_screen_has_room_for():
    names = {"count": 3, "first": ["task/environment/Dockerfile", "task/instruction.md", "task/tests/test.sh"]}
    none = {"count": 0, "first": []}
    made = {"commit": "c" * 32, "parent": None, "lands": None, "changed": names, "added": names, "deleted": none}
    events = events_of(RUN, *BEGUN, ("committed", {**made, "put_back": none, "left_out": none}))
    parts = Parts("a", events)

    files = {}
    for width in (100, 80, 60):
        page = item_page(ItemState("a"), parts.parts, 0, width, versions=parts.versions)
        (row,) = [line for line in page if " + " in line.plain]
        assert row.cell_len <= width and row.plain.endswith("   ccccccc")
        files[width] = row.plain.partition(" + ")[2].removesuffix("   ccccccc")
    assert files == {
        100: "task/environment/Dockerfile, task/instruction.md and 1 more",
        80: "task/environment/Dockerfile and 2 more",
        60: "3 files",
    }


def test_a_page_that_is_followed_fits_the_screen_and_ends_with_what_the_agent_did_last():
    problems = {"passed": False, "problems": ["The page is too short. " * 9], "results": []}
    loop = [
        each
        for n in range(2, 9)
        for each in (("checks_ended", problems), ("attempt_started", {"attempt": n, **ATTEMPT}))
    ]
    work = [("tool", {"text": f"bash: ls {n}"}) for n in range(50)]
    events = events_of(RUN, *BEGUN, *loop, REPLY, *work)
    item = fold(events).items["a"]

    for width, height in ((40, 14), (100, 24), (200, 60)):
        page = live_item_page(item, Parts("a", events).parts, 0, width, height)
        assert len(page) <= height
        assert max(line.cell_len for line in page) <= width
        assert page[-1].plain == "  0:50   bash   ls 49", "how long after its start"
        assert any(" 8 " in line.plain for line in page), "the attempt that runs"


async def test_when_only_the_points_in_all_are_too_few_the_pages_say_how_many_are_needed(world, capsys):
    quality = Rubric(LLM("judge"), {"clear": "It is clear.", "true": "It is true."}, points=5, minimum_total=9)

    @step
    async def pipeline(ws):
        (await verify(ws, [quality])).require()

    world.llm("judge", [{"clear": score(4, ("page.md", "Rain")), "true": score(4, ("page.md", "Rain"))}])
    await world.run_one(pipeline, {"page.md": "Rain."})

    needed = "rubric gives 8 of 10 points. It needs 9 in all."
    for arguments in (["item"], ["item", "1"]):
        assert main(["show", *arguments, "--records", str(world.records)]) == 0
        assert capsys.readouterr().out.count(needed) == 1
