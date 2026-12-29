"""The parts of an item's work, as its page and that of an attempt show them."""

import asyncio
import dataclasses
import json
import re
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest
from rich.text import Text

from minicomb import LLM, Agent, Reject, Rubric, TransientError, check, step, verify
from minicomb.cli import main
from minicomb.cli.item_page import item_page, live_item_page, part_page, problem_lines
from minicomb.cli.text import needed_in_all
from minicomb.engine.events import Event, ItemState, fold
from minicomb.engine.history import Did, History, Part, Turn
from minicomb.engine.record import open_record
from minicomb.engine.shortfall import Shortfall
from minicomb.harbor import solve
from tests.support.world import World, score


@check
def is_long(ws):
    if len(ws.read("page.md")) < 20:
        yield "page.md is too short"


def parts_of(world: World) -> list[Part]:
    return History("item", open_record(world.out).events()).parts


def did(part: Part) -> list[tuple[str, list[tuple[str, str]]]]:
    return [(turn.agent, [(each.kind, each.text) for each in turn.did]) for turn in part.turns]


def told(part: Part) -> tuple[Any, ...]:
    return part.number, part.step, part.agent, f"{part.attempt}/{part.attempts}", part.passed, part.outcome


def plain(lines: list[Text]) -> str:
    return "\n".join(line.plain for line in lines)


async def test_every_turn_loop_verify_and_solve_is_a_part_and_so_is_a_step_with_none_of_them(world):
    quality = Rubric(LLM("judge"), {"clear": "It is clear.", "true": "It is true."}, points=5, minimum_each=4)

    @step
    async def prepare(ws):
        ws.write("topic.md", "rain")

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

    def writer(turn):
        turn.write("page.md", "Rain." if turn.number == 1 else "Rain falls from the clouds.")
        return f"Reply {turn.number}"

    quote = ("page.md", "Rain")
    verdicts = [{"clear": score(n, quote, why=f"Fog {n}."), "true": score(5, quote, why="Yes.")} for n in (2, 4)]
    world.agent("writer", writer)
    world.llm("judge", verdicts)
    world.llm("editor", ["On rain"])
    world.agent("solver")
    world.trials(lambda trial: trial.number - 1)
    await world.run_one(pipeline)

    events = open_record(world.out).events()
    parts = History("item", events).parts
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
    assert [turn.agent for turn in parts[2].turns] == ["writer", "judge"]
    assert sum(part.tokens for part in parts) == item.tokens
    assert sum(part.cost_usd for part in parts) == pytest.approx(item.cost_usd)

    page = plain(item_page(item, parts, 0, 120)).splitlines()
    assert page[2].split() == ["step", "agent", "attempt", "time", "cost"]
    assert page[4].endswith("   page.md is too short; rubric not run")
    assert page[5].endswith("1 problem: clear 2/5")
    assert page[8].split() == ["✓", "5", "pipeline", "checks", "0:00", "passed"]
    assert page[9].endswith("1 of 2 trials passed")

    second = plain(part_page(item, parts[2], 0, 100))
    assert "Reply 2" in second
    assert '"points"' not in second, "the page says what the verdict means instead"
    assert "\n✓ is_long   ✗ rubric\nrubric gives 7 of 10 points. It needs at least 4 for each criterion.\n" in second
    assert second.index("clear   2 of 5 points, and it needs 4") < second.index("Fog 2.") < second.index("It is clear.")
    assert second.index("true   5 of 5 points") < second.index("Yes.")


async def test_calls_that_run_at_once_in_a_step_keep_apart(world):
    @check
    def is_there(ws):
        if not ws.exists("page.md"):
            yield "there is no page"

    @step
    async def pipeline(ws):
        page = ws.fork()
        page.write("page.md", "Rain.")
        await asyncio.gather(verify(ws, [is_there]), verify(page, [is_there]))
        await asyncio.gather(*(LLM("editor").ask(title) for title in ("Rain", "Wind", "Snow")))
        await asyncio.gather(*(solve(fork, Agent("solver"), times=2) for fork in (ws.fork(), page)))

    async def editor(request):
        await asyncio.sleep(0.01 if "Rain" in str(request) else 0)
        return next(title for title in ("Rain", "Wind", "Snow") if title in str(request)).upper()

    world.llm("editor", editor)
    world.agent("solver")
    world.trials(lambda trial: trial.number % 2)
    await world.run_one(pipeline)

    parts = parts_of(world)
    assert sorted((part.passed, part.problems) for part in parts[:2]) == [(False, ("there is no page",)), (True, ())]
    assert [did(part) for part in parts[2:5]] == [[("editor", [("text", said)])] for said in ("RAIN", "WIND", "SNOW")]
    assert len({part.tokens for part in parts[2:5]}) == 1, "each has only its own"
    assert [part.turns[0].trials for part in parts[5:]] == [{"passed": 1, "valid": 2, "trials": 2}] * 2
    assert all(part.ended_at for part in parts)


async def test_judges_that_work_at_once_keep_apart_also_two_of_one_name(world):
    def rubric(criterion):
        return Rubric(Agent("judge"), {criterion: f"It is {criterion}."})

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[(rubric("clear"), rubric("true"))])

    async def judge(turn):
        criterion = "clear" if "It is clear." in turn.message else "true"
        await asyncio.sleep(0.01 if criterion == "clear" else 0)
        return {criterion: score(1, ("page.md", "Rain"))}

    world.agent("writer", lambda turn: turn.write("page.md", "Rain."))
    world.agent("judge", judge)
    await world.run_one(pipeline)

    (part,) = parts_of(world)
    assert [agent for agent, _ in did(part)] == ["writer", "judge", "judge"]
    said = ["".join(text for _, text in done) for _, done in did(part)[1:]]
    assert sorted([*json.loads(text)] for text in said) == [["clear"], ["true"]]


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

    def writer(turn):
        if len(world.turns("writer")) == 1:
            raise OSError("no such disk")
        turn.write("page.md", "Rain falls from the clouds.")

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
    page = plain(item_page(ItemState("item", "done"), parts, 0, 200)).splitlines()
    assert page[3].startswith("! 1") and page[3].endswith("failed: the service is down")
    assert page[4].startswith("! 2") and "no such disk" in page[4]
    assert page[5].startswith("✗ 3") and page[5].endswith("rejected: too shy")
    assert page[6].startswith("! 4") and "failed: only 0 of 1 trials" in page[6]
    assert page[7].startswith("✓ 5")
    assert "It was rejected: too shy" in plain(part_page(ItemState("item"), parts[2], 0, 100))


async def test_a_turn_that_is_retried_stays_one_turn_and_tells_the_errors(world):
    @step
    async def pipeline(ws):
        await Agent("writer").chat(ws).say("Write page.md.")
        await Agent("writer").work(ws, "Write page.md.")

    def writer(turn):
        if len(world.turns("writer")) in (1, 3):
            raise TransientError("the line is busy")
        return "Done."

    world.agent("writer", writer)
    await world.run_one(pipeline)

    parts = parts_of(world)
    assert [part.outcome for part in parts] == ["", ""]
    for part in parts:
        ((agent, (retry, *text)),) = did(part)
        assert agent == "writer"
        assert retry[0] == "retry" and retry[1].endswith("the line is busy")
        assert text == [("text", "Done.")]


async def test_a_turn_that_ran_out_of_time_says_so(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.")

    async def writer(turn):
        if turn.number == 1:
            await asyncio.Event().wait()

    world.agent("writer", writer, turn_timeout_s=0.1)
    await world.run_one(pipeline)

    assert parts_of(world)[0].turns[0].error == "The turn took longer than 0.1 seconds, so it was stopped."


async def test_what_a_check_does_itself_is_not_the_end_of_the_attempt(world):
    @check
    async def both(ws):
        await Agent("helper").work(ws.fork(), "Look at page.md.")
        for problem in (await verify(ws, [is_long])).problems:
            yield problem
        yield "it has no title"

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[both], attempts=1)

    world.agent("writer", lambda turn: turn.write("page.md", "Rain."))
    world.agent("helper", lambda turn: "Fine.")
    await world.run_one(pipeline)

    (part,) = parts_of(world)
    assert [turn.agent for turn in part.turns] == ["writer", "helper"]
    assert part.problems == ("page.md is too short", "it has no title")


async def test_the_pages_say_where_the_files_are_that_the_checks_turned_down(world, capsys):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[is_long], attempts=2)

    world.agent("writer", lambda turn: turn.write("page.md", f"Rain {turn.number}."))
    await world.run_one(pipeline)

    def show(*arguments: str) -> str:
        assert main(["show", str(world.out), "item", *arguments]) == 0
        return capsys.readouterr().out

    folder = next(world.out.glob("items/item/calls/*.work/files"))
    assert (folder / "page.md").read_text() == "Rain 2."
    assert f"last attempt   {folder}/\n" in show()
    assert f"{folder}/\n" in show("2")
    assert f"{folder}/\n" not in show("1"), "the record has only those of the last attempt"

    assert main(["show", str(world.out), "item", "3"]) == 2
    assert "item has no attempt 3; the last is 2" in capsys.readouterr().err


async def test_the_page_of_an_attempt_says_which_model_worked_and_where_all_that_is_kept_of_it_is(world, capsys):
    quality = Rubric(LLM("judge"), {"clear": "It is clear."}, points=5, minimum_each=4)

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write about rain.", until=[quality])
        await verify(ws, [quality])
        await solve(ws, Agent("solver"), times=1)

    world.agent("writer", lambda turn: turn.write("page.md", "Rain."))
    world.agent("solver")
    world.llm("judge", [{"clear": score(5, ("page.md", "Rain"))}] * 2)
    world.trials(lambda trial: 1)
    await world.run_one(pipeline)

    def show(*arguments: str) -> tuple[str, dict[str, Path]]:
        assert main(["show", str(world.out), "item", *arguments]) == 0
        page = capsys.readouterr().out
        return page, {name: Path(path) for name, path in re.findall(r"^(\w+) +(/.+)$", page, re.MULTILINE)}

    attempt, kept = show("1")
    model = open_record(world.out).state().models
    assert [agents for agents in model.values()] == [["writer"], ["judge"], ["solver"]]
    assert re.search(f"writer   {next(iter(model))}   0:00", attempt)
    assert attempt.startswith("\n✓ item   passed   row 1   pipeline   attempt 1 of 3   0:00   $0.0")
    assert kept.keys() >= {"files", "messages"}
    assert "Write about rain." in kept["messages"].read_text()

    assert show("2")[1].keys() == {"messages"}, "a `verify` changes no files"
    assert [path.is_dir() for name, path in show("3")[1].items() if name == "trials"] == [True]

    used = r"writer/1 \(writer\), judge/1 \(judge\), solver/1 \(solver\)\n"
    assert main(["show", str(world.out)]) == 0
    assert re.search(f"\nStarted [-0-9]+ [:0-9]+ with {used}", capsys.readouterr().out)
    await world.run_one(pipeline)
    assert main(["show", str(world.out)]) == 0
    assert re.search(f"\nResumed [-0-9]+ [:0-9]+. All runs together used {used}", capsys.readouterr().out)


async def test_the_files_of_an_attempt_are_never_those_of_another(world, capsys):
    @step
    async def pipeline(ws):
        await verify(ws, [is_long])
        await Agent("writer").work(ws, "Write page.md.", until=[is_long])

    def writer(turn):
        if turn.number == 2:
            raise OSError("no such disk")
        turn.write("page.md", "Rain.")

    world.agent("writer", writer)
    await world.run_one(pipeline, {"page.md": ""})

    def show(number: str) -> str:
        assert main(["show", str(world.out), "item", number]) == 0
        return capsys.readouterr().out

    assert "page.md is too short" in show("1"), "a `verify` has a page too, but no files"
    assert re.search("files .*writer.work/files/\n", show("2"))
    assert "writer.work/files" not in show("3")
    assert "It failed: OSError: no such disk" in show("3")


async def test_after_redo_an_earlier_attempt_does_not_show_what_a_later_one_left(world, capsys):
    @step
    async def draft(ws):
        await Agent("writer").work(ws, "Write page.md.")

    @step
    async def pipeline(ws):
        await draft(ws)

    world.agent("writer", lambda turn: turn.write("page.md", f"Rain {len(world.turns('writer'))}."))
    await world.run_one(pipeline)
    await world.run_one(pipeline, redo=("draft",))

    kept = []
    for number in ("1", "2"):
        assert main(["show", str(world.out), "item", number]) == 0
        kept.append(re.findall("^(?:files|sessions) +(.*)\n", capsys.readouterr().out, re.MULTILINE))
    assert [len(paths) for paths in kept] == [0, 2]
    assert (Path(kept[1][0]) / "page.md").read_text() == "Rain 2."


async def test_the_last_attempt_is_named_only_for_a_loop_that_was_turned_down(world, capsys):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.")
        raise Reject("too shy")

    world.agent("writer", lambda turn: turn.write("page.md", "Rain."))
    await world.run_one(pipeline)

    assert main(["show", str(world.out), "item"]) == 0
    assert "last attempt" not in capsys.readouterr().out


async def test_the_page_says_that_the_files_of_an_earlier_attempt_are_gone(world, capsys):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[is_long], attempts=2)

    world.agent("writer", lambda turn: turn.write("page.md", "Rain."))
    await world.run_one(pipeline)

    said = "The record has no files of this attempt, only of the last one whose turn ended."
    for number, is_gone in (("1", True), ("2", False)):
        assert main(["show", str(world.out), "item", number]) == 0
        assert (said in capsys.readouterr().out) == is_gone


async def test_an_attempt_names_only_the_sessions_of_its_own_run(world, capsys):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[is_long], attempts=2)

    world.agent("writer", lambda turn: turn.write("page.md", "Rain."))
    await world.run_one(pipeline, {"topic.md": "rain"})
    await world.run_one(pipeline, {"topic.md": "fog"}, again=("rejected",))

    folders = []
    for number in ("1", "2", "3", "4"):
        assert main(["show", str(world.out), "item", number]) == 0
        folders.append(re.findall("sessions +(.*)\n", capsys.readouterr().out))
    assert folders[0] == folders[1] != folders[2] == folders[3]
    assert [len(each) for each in folders] == [1, 1, 1, 1]


def test_a_good_criterion_is_shown_when_its_name_ends_like_that_of_a_bad_one():
    problem = Shortfall("code_style", 2, 5, "Clean code.", "It is long.")
    scores = {"code_style": 2, "style": 5}
    result = {
        "name": "rubric",
        "passed": False,
        "problems": [str(problem)],
        "scores": scores,
        "out_of": 5,
        "reasons": {"style": "Neat."},
    }
    part = Part(1, 1, "pipe", 0, 1, passed=False, problems=(str(problem),), results=(result,))
    assert "style   5 of 5 points\n  Neat." in plain(part_page(ItemState("a"), part, 0, 100))


def events_of(*happened: tuple[Any, ...]) -> list[Event]:
    """One a second, in the step `pipe/draft` of the item `a`, or of none if it is about the run."""
    events = []
    for at, (kind, data) in enumerate(happened, start=1):
        of_run, of_item = kind.startswith("run_"), kind.startswith("item_")
        step = None if of_run or of_item else "pipe/draft"
        events.append(Event(kind, at, None if of_run else "a", step, data))
    return events


RUN = ("run_started", {"pipeline": "pipe", "items": ["a"], "only": []})
ATTEMPT = {"attempts": 3, "agent": "writer"}
BEGUN = [("item_started", {}), ("step_started", {}), ("attempt_started", {"attempt": 1, **ATTEMPT})]


@pytest.mark.parametrize("died", [False, True])
def test_an_attempt_that_was_cut_off_did_not_fail_and_the_next_run_goes_on(died):
    end = [] if died else [("step_ended", {"outcome": "failed"}), ("run_ended", {})]
    again = [("item_started", {}), ("step_started", {}), ("attempt_started", {"attempt": 2, **ATTEMPT})]
    found = ("checks_ended", {"passed": True, "problems": [], "results": []})
    parts = History("a", events_of(RUN, *BEGUN, *end, RUN, *again, found)).parts

    assert [(part.number, part.run, part.attempt, part.outcome) for part in parts] == [
        (1, 1, 1, "stopped"),
        (2, 2, 2, ""),
    ]
    assert parts[0].ended_at == (4 if died else 5), "not when the next run began"

    item = ItemState("a", "done", started_at=1, ended_at=9)
    page = plain(item_page(item, parts, 0, 100)).splitlines()
    assert "stopped" in page[3]
    assert page[4].strip() == "started again"
    assert "passed" in page[5]


def test_every_turn_of_an_item_that_ended_has_ended_also_in_a_record_of_v0_1_0():
    turns = [("turn_started", {"agent": agent}) for agent in ("editor", "critic")]
    events = events_of(RUN, *BEGUN[:2], *turns, ("item_ended", {"status": "done", "reason": None}))
    assert [part.ended_at for part in History("a", events).parts] == [6, 6]


def test_a_page_that_is_followed_fits_the_screen_and_ends_with_what_the_agent_did_last():
    problems = {"passed": False, "problems": ["The page is too short. " * 9], "results": []}
    loop = [
        each
        for n in range(2, 9)
        for each in (("checks_ended", problems), ("attempt_started", {"attempt": n, **ATTEMPT}))
    ]
    work = [("tool", {"text": f"bash: ls {n}"}) for n in range(50)]
    events = events_of(RUN, *BEGUN, *loop, ("turn_started", {"agent": "writer"}), *work)
    item = fold(events).items["a"]

    for width, height in ((40, 14), (100, 24), (200, 60)):
        page = live_item_page(item, History("a", events).parts, 0, width, height)
        assert len(page) <= height
        assert max(line.cell_len for line in page) <= width
        assert page[-1].plain == "  0:50   → bash: ls 49", "how long after its start"
        assert any(" 8 " in line.plain for line in page), "the attempt that runs"


def test_the_page_of_an_item_that_runs_says_how_long_it_has_been_quiet():
    events = events_of(RUN, *BEGUN, ("turn_started", {"agent": "writer"}))
    item, parts = fold(events).items["a"], History("a", events).parts
    assert "quiet for" not in "\n".join(plain(live_item_page(item, parts, 200, 80, 24)).splitlines())
    assert "quiet for 16:35" in "\n".join(plain(live_item_page(item, parts, 1000, 80, 24)).splitlines())
    narrow = plain(live_item_page(item, parts, 1000, 24, 24)).splitlines()
    assert any("writer" in line for line in narrow[1:4])
    assert any("quiet for 16:35" in line for line in narrow[1:4]), "in a line of its own"


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ('{"clear": {"why": "It names no habitat.", "points": 2}', "writing its answer"),
        ('The Node version is too old.\nI will set "node": ">=22".', 'I will set "node": ">=22".'),
        ("This is the file.\n" * 40 + '{"name": "guide", "version": 2}\nIt is done.', "It is done."),
    ],
)
def test_while_an_item_runs_its_page_leaves_out_only_an_answer_in_json(text, shown):
    events = events_of(RUN, *BEGUN, ("turn_started", {"agent": "writer"}), ("text", {"text": text}))
    page = live_item_page(fold(events).items["a"], History("a", events).parts, 0, 80, 24)
    assert page[-1].plain.endswith(f"   {shown}")


def test_the_page_of_an_item_that_runs_keeps_what_the_agent_before_did_while_there_is_room():
    turns = [("turn_started", {"agent": "writer"}), ("tool", {"text": "bash: ls"}), ("text", {"text": "It is done."})]
    turns += [
        ("turn_ended", {"agent": "writer", "error": None}),
        ("turn_started", {"agent": "judge"}),
        ("tool", {"text": "read: a.md"}),
    ]
    events = events_of(RUN, *BEGUN, *turns)
    item, parts = fold(events).items["a"], History("a", events).parts

    def told(height: int) -> list[str]:
        page = [line.plain for line in live_item_page(item, parts, 0, 80, height)]
        assert len(page) <= height
        return [word for word in ("bash: ls", "It is done.", "read: a.md") if any(word in line for line in page)]

    assert told(24) == ["bash: ls", "It is done.", "read: a.md"]
    assert told(11) == ["It is done.", "read: a.md"], "the last that it did"
    assert told(9) == ["read: a.md"]


async def test_a_step_that_a_later_run_only_finds_again_is_no_part_of_it_unless_it_fails(world):
    disk_is_full = True

    @step
    async def draft(ws):
        await Agent("writer").work(ws, "Write page.md.")

    @step
    async def measure(ws):
        await verify(ws, [is_long])
        if disk_is_full:
            raise OSError("no space left")

    @step
    async def pipeline(ws):
        await draft(ws)
        await measure(ws)
        await verify(ws, [is_long, is_long])

    world.agent("writer", lambda turn: turn.write("page.md", "Rain."))
    await world.run_one(pipeline)
    await world.run_one(pipeline)
    disk_is_full = False
    await world.run_one(pipeline)
    parts = [(part.run, part.step, part.status) for part in parts_of(world)]
    first = [(1, "pipeline/draft", "done"), (1, "pipeline/measure", "rejected")]
    assert parts == [*first, (2, "pipeline/measure", "failed"), (3, "pipeline", "rejected")]


def test_what_was_found_stands_below_a_row_when_it_does_not_fit_beside_it():
    parts = [Part(n, 1, "pipe", 0, 1, passed=False, problems=(text,)) for n, text in ((1, "a" * 50), (2, "short"))]
    item = ItemState("a", "rejected")
    beside = [
        bool(re.search("  (a+|short)$", line)) for line in plain(item_page(item, parts, 0, 100)).splitlines()[3:5]
    ]
    assert beside == [True, True]
    first, below, second = plain(item_page(item, parts, 0, 60)).splitlines()[3:6]
    assert (first.split()[-1], below) == ("0:01", "    " + "a" * 50)
    assert second.endswith("   short")


def test_columns_that_leave_no_room_make_no_empty_lines():
    part = Part(1, 1, "pipe/write_the_introduction_of_the_guide", 0, 1, agent="the_writer_of_introductions")
    other = dataclasses.replace(part, number=2, step="pipe/write_the_end_of_the_guide")
    page = plain(item_page(ItemState("a", "done"), [part, other], 0, 60)).splitlines()
    assert all(line.strip() for line in page[2:])
    assert "✓ a   row 1   " in plain(part_page(ItemState("a", "done"), part, 0, 60)), "nothing was found, so no gap"


def test_the_trials_of_a_check_do_not_look_like_the_result_of_an_attempt():
    noop = Turn("noop_fails", 1, ended_at=2, trials={"passed": 0, "valid": 1, "trials": 1})
    writer = Turn("writer", 0, "some/model", ended_at=1, tokens=2000, cost_usd=0.01)
    part = Part(1, 1, "pipe", 0, 2, agent="writer", attempt=1, attempts=3, turns=[writer, noop], passed=True)
    item = ItemState("a", "done")
    assert re.search(r"✓ 1   writer   1/3 +0:02   passed$", plain(item_page(item, [part], 2, 80)), re.M)
    lines = plain(part_page(item, part, 2, 80)).splitlines()
    assert "writer   some/model   0:01   $0.010   2.0k tokens" in lines
    assert "noop_fails   0:01" in lines, "it uses no model"

    solve = Part(1, 1, "pipe", 0, 2, agent="solver", turns=[dataclasses.replace(noop, agent="solver")])
    assert "0 of 1 trial passed" in plain(item_page(item, [solve], 2, 80))


@pytest.mark.parametrize("verdict", ['{"clear": {"points": 5}}', '```json\n{"clear": {"points": 5}}\n```\n'])
def test_the_verdict_of_a_judge_is_told_once(verdict):
    judge = Turn("judge", 0, "some/model", ended_at=1, did=[Did("tool", "read: a.md", 0), Did("text", verdict, 1)])
    result = {"name": "rubric", "passed": True, "problems": [], "scores": {"clear": 5}, "out_of": 5}
    part = Part(
        1, 1, "pipe", 0, 1, agent="writer", attempt=1, attempts=3, turns=[judge], passed=True, results=(result,)
    )
    page = plain(part_page(ItemState("a", "done"), part, 1, 80))
    assert "read: a.md" in page
    assert "points" in page and '"points"' not in page and "```" not in page


def test_only_a_rubric_tells_its_points_in_its_own_words():
    own = {"name": "links", "passed": False, "problems": ["dead"], "scores": {"a": 3, "b": 4}, "out_of": 5}
    part = Part(1, 1, "pipe", 0, 1, passed=False, problems=("dead",), results=({**own, "note": "Two\nlinks."},))
    page = plain(part_page(ItemState("a", "rejected"), part, 0, 80))
    assert "✗ links 7 of 10 points" in page
    assert "Two" not in page


def test_a_page_that_is_too_long_shows_first_what_stops_the_item():
    why = "It names no habitat. " * 40
    clear = str(Shortfall("clear", 2, 5, "A child can follow it.", why, "a.md: 'x'", needs=4))
    short = str(Shortfall("short", 4, 5, "It is short.", why, enough=True))
    lines = [line.plain for line in problem_lines([clear, short], 80, 4)]
    assert [line.endswith("…") for line in lines] == [False] * 4 + [True] + [False] * 2 + [True]
    assert max(map(len, lines)) <= 80
    assert "asked for" not in "".join(lines)
    whole = "Short enough."
    assert [line.plain for line in problem_lines([str(Shortfall("clear", 2, 5, "Asked.", whole))], 80, 4)][1:] == [
        f"  {whole}"
    ], "nothing is missing from it"


async def test_when_only_the_points_in_all_are_too_few_the_pages_say_how_many_are_needed(world, capsys):
    quality = Rubric(LLM("judge"), {"clear": "It is clear.", "true": "It is true."}, points=5, minimum_total=9)

    @step
    async def pipeline(ws):
        (await verify(ws, [quality])).require()

    world.llm("judge", [{"clear": score(4, ("page.md", "Rain")), "true": score(4, ("page.md", "Rain"))}])
    await world.run_one(pipeline, {"page.md": "Rain."})

    needed = "rubric gives 8 of 10 points. It needs 9 in all."
    for arguments in ([], ["item"], ["item", "1"]):
        assert main(["show", str(world.out), *arguments]) == 0
        assert capsys.readouterr().out.count(needed) == 1


def test_when_a_criterion_lacks_points_that_says_enough():
    problems = (
        str(Shortfall("clear", 3, 5, "Asked.", "Vague.", needs=4)),
        str(Shortfall("true", 5, 5, "", "", enough=True)),
    )
    note = "rubric gives 8 of 10 points. It needs 9 in all and at least 4 for each criterion."
    item = ItemState("a", "rejected", problems=problems, checks=({"problems": [*problems], "note": note},))
    assert not needed_in_all(item)
    assert needed_in_all(dataclasses.replace(item, problems=problems[1:])) == note


async def test_the_files_that_a_loop_makes_are_a_check_like_any_other(world, capsys):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[_is_short], makes="page.md", attempts=1)

    @check
    def _is_short(ws):
        return "It is long."

    world.agent("writer", lambda turn: turn.write("page.md", "Rain."))
    await world.run_one(pipeline)
    assert main(["show", str(world.out), "item", "1"]) == 0
    assert "✓ made   ✗ _is_short" in capsys.readouterr().out
    assert [result["name"] for result in parts_of(world)[0].results] == ["made", "_is_short"]


async def test_in_a_terminal_the_page_of_an_item_shortens_what_was_found_to_fit(world, capsys, monkeypatch):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[has_much_to_say], attempts=1)

    @check
    def has_much_to_say(ws):
        return [f"{n}: {'It says too little about the otter. ' * 30}" for n in range(3)]

    world.agent("writer", lambda turn: turn.write("page.md", "Rain."))
    await world.run_one(pipeline)

    def lines() -> int:
        capsys.readouterr()
        assert main(["show", str(world.out), "item"]) == 0
        return len(capsys.readouterr().out.splitlines())

    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("LINES", "100")
    assert lines() > 45
    monkeypatch.setenv("LINES", "45")
    assert lines() <= 45
