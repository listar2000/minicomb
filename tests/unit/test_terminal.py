"""The page of a run in a terminal: its size, what comes first, what an agent may write to it, and what it leaves
behind."""

import asyncio
import dataclasses
import io
import re
import sys
import time
import unicodedata
from collections.abc import Callable
from typing import Any

import pytest
from rich.console import Console
from rich.text import Text

from minicomb import LLM, TransientError, step
from minicomb.cli.display import _draw, display
from minicomb.cli.item_page import live_item_page
from minicomb.cli.run_page import final_page, live_page, to_follow
from minicomb.cli.text import first_lines, last_said
from minicomb.engine.events import Event, ItemState, Place, RunState, fold
from minicomb.engine.kept import Kept, Machine, Save
from minicomb.engine.shortfall import Shortfall
from minicomb.engine.trees import File, committed, kinds_of


def console(width: int = 100, height: int = 24, *, terminal: bool = False) -> Console:
    return Console(file=io.StringIO(), width=width, height=height, force_terminal=terminal, legacy_windows=False)


def running(id: str, **fields: Any) -> ItemState:
    return ItemState(id, "running", ["pipe", "pipe/draft"], attempt=1, attempts=3, **fields)


def run_of(*items: ItemState) -> RunState:
    return RunState("pipe", {item.id: item for item in items}, started_at=1)


def plain(lines: list[Text]) -> list[str]:
    return [line.plain for line in lines]


@pytest.mark.parametrize("width", [40, 80, 200])
@pytest.mark.parametrize("height", [12, 24, 60])
def test_more_items_than_lines_still_fit_and_the_rest_is_counted(width, height):
    items = [running(f"running-{n}", text="A long line. " * 30, last_at=1 + n % 3 * 499) for n in range(30)]
    items += [ItemState(f"failed-{n}", "failed", reason=f"Endpoint {n} stayed down. " * 9) for n in range(30)]

    lines = live_page(run_of(*items), 1000, width, height)

    assert len(lines) <= height
    assert max(line.cell_len for line in lines) <= width
    shown = "\n".join(line.plain for line in lines)
    for kind, others in (("running-", "more running"), ("failed-", "more rejected or failed")):
        left_out = next((int(line.split()[1]) for line in shown.splitlines() if others in line), 0)
        assert shown.count(kind) + left_out == 30


def test_why_no_more_items_start_takes_little_room_and_is_whole_afterwards():
    state = run_of(running("heron"), ItemState("otter", "failed", reason="No."), ItemState("newt"))
    state.no_more = "HTTP 429: " + "It is used up. " * 90

    lines = plain(live_page(state, 9, 80, 24))

    assert lines[-3].startswith("No more items start, because several in a row failed like this: HTTP")
    assert lines[-1].endswith("…")
    assert len(lines) <= 24


def test_a_running_item_gets_as_many_lines_as_there_is_room_for():
    problems = tuple(str(Shortfall(name, 1, 5, "", "")) for name in ("clear", "complete", "correct", "consistent"))
    items = [running(f"item-{n}", agent="writer", text="→ bash: ls", problems=problems) for n in range(4)]
    found = "4 problems: clear 1/5, complete 1/5, correct 1/5, consistent 1/5"

    def page(width: int, height: int) -> list[str]:
        lines = plain(live_page(run_of(*items), 0, width, height))
        assert len(lines) <= height
        return lines

    assert page(80, 24)[2:4] == [f"    {found}", "    → bash: ls"]
    assert page(80, 14)[2] == f"    {found}   → bash…"
    assert page(80, 12)[2].startswith("⠋ item-1 "), "one line for each"
    assert page(140, 12)[2:4] != [f"    {found}", "    → bash: ls"]
    assert page(140, 14)[1].endswith(f"   {found}"), "beside it, if it fits there"
    items[0].last_at = -400
    assert page(80, 14)[2].startswith("    quiet for 6:40   → bash: ls   4 problems"), "first what may need a look"


def test_in_a_very_small_terminal_the_totals_stay():
    items = [running(f"running-{n}", last_at=1, some_cost_unknown=True) for n in range(30)]
    items += [ItemState(f"failed-{n}", "failed", reason=f"Endpoint {n} stayed down.") for n in range(30)]
    for height in range(5, 12):
        lines = plain(live_page(run_of(*items), 1000, 40, height))
        assert len(lines) <= height
        assert "◷ 30 quiet" in lines[-1]


def test_with_many_items_those_that_may_need_a_look_come_first():
    items = [running(f"busy-{n}", text="→ bash: ls", last_at=990) for n in range(50)]
    items.insert(20, running("retried", last_at=980, retrying="endpoint overloaded", retry=1))
    items.insert(30, running("quiet", text="→ bash: python tool.py --forever", last_at=700))
    items.insert(40, running("quieter", text="→ bash: make world", last_at=400))
    items.append(running("in-trials", trials=5, trials_ended=2, waits_for_trials=True, last_at=100))
    items += [ItemState(f"done-{n}", "done") for n in range(50)]

    shown = plain(live_page(run_of(*items), 1000, 80, 24))

    first = next(n for n, line in enumerate(shown) if "quieter" in line)
    rows = [("quieter", "quiet for 10:00", "make world"), ("quiet", "quiet for 5:00", "→ bash: python tool")]
    for n, (id, *texts) in enumerate([*rows, ("retried", "retry 1", "endpoint overloaded")]):
        assert all(text in shown[first + n] for text in (id, *texts))
    assert "busy-0" in shown[first + 3]
    assert "1 retrying   ◷ 2 quiet" in shown[-1]
    assert not any("done-" in line for line in shown), "they are only counted"


def test_items_that_all_fit_stay_where_they_are_when_one_is_quiet():
    items = [running("a", last_at=990), running("b", last_at=400), running("c", last_at=990)]
    shown = plain(live_page(run_of(*items), 1000, 80, 24))
    assert [line[2] for line in shown if "draft, attempt 1/3" in line] == ["a", "b", "c"]
    assert sum("quiet for" in line for line in shown) == 1


def test_an_item_is_quiet_after_five_minutes():
    """An agent that thinks, or runs a test suite, often says nothing for two or three."""
    for last_at, quiet in ((702, False), (698, True)):
        page = plain(live_page(run_of(running("a", last_at=last_at)), 1000, 80, 24))
        assert ("quiet for 5:02" in "\n".join(page)) == quiet


def test_an_item_that_is_retried_shows_the_error_before_what_was_found():
    problems = ("The page is too short. " * 9,)
    retried = running("retried", retrying="endpoint overloaded", retry=2, problems=problems)
    busy = [running(f"busy-{n}", last_at=1000) for n in range(30)]
    for others in ([], busy):
        page = plain(live_page(run_of(*others, retried), 1000, 80, 24))
        assert any("retry 2: endpoint overloaded" in line for line in page)


def test_only_a_page_that_moves_has_a_mark_that_moves():
    run = run_of(running("a", last_at=990))
    assert {plain(live_page(run, 1000 + n / 10, 80, 24))[1][0] for n in range(3)} == set("⠋⠙⠹")
    assert plain(final_page(run, {}, 1000, 80))[1].startswith("▸ a ")


def test_items_that_are_done_stay_while_there_is_room():
    items = [ItemState("a", "done", ended_at=9), running("b"), ItemState("c", "done", ended_at=5), ItemState("d")]
    shown = plain(live_page(run_of(*items), 1000, 80, 24))
    assert [line[2] for line in shown if re.match("[✓⠋] ", line)][:3] == ["c", "a", "b"], "in the order they ended"
    assert "2 of 4 items ended" in shown[-2]
    assert re.findall("[✓▸·] [^✓▸·]+(?<! )", shown[-1]) == ["✓ 2 done", "▸ 1 running", "· 1 waiting"]


def test_while_a_run_goes_on_items_that_ended_with_the_same_words_share_a_row():
    items = [ItemState(f"item-{n}", "failed", reason="No key", cost_usd=0.5, ended_at=n) for n in range(40)]
    items += [ItemState("other", "failed", reason="KeyError", ended_at=20), running("busy")]

    for width, height in ((100, 24), (40, 14)):
        lines = live_page(run_of(*items), 1000, width, height)
        shown = "\n".join(plain(lines))
        assert len(lines) <= height
        assert shown.count("No key") == 1
        assert shown.count("KeyError") + shown.count("… 1 more rejected or failed") == 1
        assert re.search(r"! 40 items +failed +\$20\.00", shown)
        assert shown.count("item-") + sum(map(int, re.findall(r"… (\d+) more\n", shown))) == 40


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("I see.\n→ bash: cd /work && set -e; ls\n", "→ bash: ls"),
        ('→ bash: export URL=http://here A="x y" && B=2 python run.py', "→ bash: python run.py"),
        ('→ bash: cd "/my folder" && ls', "→ bash: ls"),
        ("→ bash: cd /work", "→ bash: cd /work"),
        ("→ bash: N=$(grep -c foo a.txt); echo $N", "→ bash: N=$(grep -c foo a.txt); echo $N"),
        (r'→ bash: A="a \"b c\" d" B=\ b ls', "→ bash: ls"),
        ("→ bash: A=$HOME && B=${A:-b c} make", "→ bash: B=${A:-b c} make"),
        ('→ bash: cd /work && OUT="`python x.py`" && ls', '→ bash: OUT="`python x.py`" && ls'),
        ("Two things:\n---\n", "Two things:"),
        ('{"clear": {"why": "It names', "writing its answer"),
        ('  "points": 3,\n}\n', "writing its answer"),
        ('"points": 3, "why": "It names', "writing its answer"),
        ("names no habitat. " * 40 + '", "points": 3, "short": {"why": "One', "writing its answer"),
        ("A list: [1, 2]", "A list: [1, 2]"),
        ('I will set "node": ">=22" and run it.', 'I will set "node": ">=22" and run it.'),
        ("{habitat} is missing from the page", "{habitat} is missing from the page"),
        ("The sum is\n42\n", "42"),
    ],
)
def test_the_line_of_what_an_agent_does_leaves_out_what_says_nothing(text, shown):
    assert last_said(text) == shown


def test_nothing_an_agent_writes_can_change_the_terminal():
    hostile = "\x1b[2J\x1b]0;title\x07\x9b2J\r\u202eabc [/b] [red]蒼鷺 👩\u200d🚀 ❤\ufe0f\ud800\x00 " * 3
    items = [
        running("text" + hostile, text=hostile),
        running("retry", retrying=hostile),
        running("problem", problems=(hostile,)),
        ItemState("reason", "rejected", reason=hostile, problems=(hostile, str(Shortfall("c", 1, 5, "", hostile)))),
    ]
    screen = console(80)

    screen.print(*live_page(run_of(*items), 0, 80, 40), sep="\n")
    screen.print(*final_page(run_of(*items), {}, 0, 80, 40), sep="\n")

    shown = screen.file.getvalue()
    assert shown.count("[/b] [red]蒼鷺") >= 8
    assert [c for c in shown if unicodedata.category(c)[0] == "C" and c != "\n"] == []


def test_a_running_item_shows_who_works_what_was_found_last_and_what_is_done():
    clear = str(Shortfall("clear", 2, 5, "A child can follow it.", "It names no habitat.", needs=4))
    short = str(Shortfall("short", 4, 5, "It is short.", "One word is too many.", enough=True))
    writing = running("a", agent="writer", text="I see.\n→ bash: cd /work && set -e; ls\n", problems=(clear, short))
    checking = running("b", checking=True, text="Done.")

    header, *rows = plain(live_page(run_of(writing, checking), 0, 100, 24))[:5]

    assert header.split() == ["item", "status", "time", "cost"]
    assert rows[0].endswith("writer in draft, attempt 1/3   1 problem: clear 2/5"), "short has the points it needs"
    assert rows[1] == "    → bash: ls"
    assert rows[2].endswith("checks in draft, attempt 1/3")
    assert rows[3] == "    the checks are running"


def test_an_item_says_that_a_sandbox_starts_while_it_has_nothing_else_to_show():
    def says(**fields: Any) -> tuple[str, str]:
        item = running("a", agent="writer", **fields)
        return live_page(run_of(item), 0, 100, 24)[2].plain, live_item_page(item, [], 0, 100, 24)[1].plain

    where = "  writer in draft, attempt 1/3"
    assert says() == ("    a sandbox starts", f"{where}   a sandbox starts")
    docker = Machine("docker", {})
    assert says(kept=Kept(save=Save("s1", "", docker, 1)))[0] == "    a sandbox starts from the last save"
    assert says(kept=Kept(machines={"m1": docker}))[0] == "    no output yet"
    assert says(text="I see.") == ("    I see.", where), "that of another agent starts"


def test_an_item_seems_to_write_only_while_someone_has_a_reply():
    def page(*happened: tuple[Any, ...]) -> str:
        run = Event("run_started", 0, data={"pipeline": "pipe", "items": ["a"], "only": []})
        events = [run, Event("item_started", 0, "a"), Event("step_started", 0, "a", "pipe")]
        events += [Event(kind, 0, "a", "pipe", *data_and_call) for kind, *data_and_call in happened]
        return "\n".join(plain(live_page(fold(events), 0, 80, 24)))

    def reply(agent: str) -> list[tuple[Any, dict[str, Any]]]:
        return [("reply_started", {"agent": agent}), ("text", {"text": '{"clear": 5}'})]

    ended = "reply_ended", {"agent": "judge"}
    passed = "checks_ended", {"passed": True, "problems": []}
    assert "judge\n    writing its answer" in page(*reply("judge"))
    for events in ([*reply("judge"), ended], [*reply("judge"), ended, passed]):
        assert "the pipeline's own code runs" in page(*events)
        assert "writing" not in page(*events)
    beside = *reply("judge"), ended, *reply("writer"), (*passed, "verify")
    assert "writer\n    writing its answer" in page(*beside), "the checks of another call"


def test_a_cost_that_may_be_too_low_does_not_look_exact():
    known = running("a", started_at=1, cost_usd=0.25)
    partly = running("b", started_at=1, cost_usd=0.05, some_cost_unknown=True)
    unknown = running("c", started_at=1, some_cost_unknown=True)
    small = running("d", started_at=1, cost_usd=0.0042)
    large = running("e", started_at=1, cost_usd=1234.5, some_cost_unknown=True)
    estimated = running("f", started_at=1, cost_usd=0.5, some_cost_estimated=True)

    def costs(*items: ItemState) -> list[str]:
        """One for each item, and the run's."""
        return re.findall(r"1:05 +(\$ \?|≈?\$\S+)", "\n".join(plain(live_page(run_of(*items), 66, 80, 24))))

    assert costs(known, partly, unknown) == ["$0.25", "$0.050+", "$ ?", "$0.30+"]
    assert costs(unknown) == ["$ ?", "$ ?"]
    assert costs(large) == ["$1,234.50+", "$1,234.50+"]
    assert costs(small) == ["$0.004", "$0.004"], "what is cheap does not look free"
    assert costs(known, estimated, partly) == ["$0.25", "≈$0.50", "$0.050+", "≈$0.80+"]
    rows = [plain(live_page(run_of(item), 66, 80, 24))[1] for item in (known, unknown, small, estimated)]
    assert len({row.index("draft") for row in rows}) == 1, "nothing moves when what is known changes"


@pytest.mark.parametrize("width", [44, 80])
def test_the_page_never_gets_wider_than_the_terminal_or_leaves_out_what_ctrl_c_does(width):
    """A line that is too wide takes two, and then the page is higher than the screen."""
    screen = console(width, terminal=True)
    names = ["a" * 90 + "z", "b" * 90 + "z"]
    with _draw(
        screen, note=lambda: "Ctrl-C stops the run. The same command goes on with it.", watch="minicomb watch june"
    ) as show:
        show(Event("run_started", 0, data={"pipeline": "pipe", "items": names, "only": []}))
        show(Event("item_started", 1, names[0]))
        show(Event("item_ended", 2, names[1], data={"status": "failed", "reason": "KeyError"}))

    drawn = re.sub(r"\x1b\[[^a-zA-Z]*[a-zA-Z]", "", screen.file.getvalue()).splitlines()
    assert max(map(len, drawn)) <= width
    assert not any("z" in line for line in drawn), "the rest of an ID is not on a line of its own"
    assert any(line.startswith("Ctrl-C stops the run.") for line in drawn)


def test_the_page_says_how_to_follow_the_item_that_is_quiet_for_the_longest():
    state = run_of(running("busy", last_at=990), running("quiet one", last_at=500), ItemState("done", "done"))
    item, graph = plain(to_follow(state, "minicomb watch june", 1000))
    assert item.endswith(": minicomb watch june 'quiet one'")
    assert graph.endswith(": minicomb watch june --graph")
    assert not to_follow(run_of(ItemState("done", "done")), "minicomb watch june", 1000), "nothing is running"


def test_the_drawing_is_gone_when_the_run_ends():
    screen = console(terminal=True)

    with _draw(screen, note=lambda: "Ctrl-C stops the run.") as show:
        show(Event("run_started", 0, data={"pipeline": "pipe", "items": ["a"], "only": []}))
        show(Event("item_started", 1, "a"))

    drawn, _, left = screen.file.getvalue().rpartition("\x1b[2K")
    assert "Ctrl-C stops the run." in drawn
    assert not re.sub(r"\x1b\[[^a-zA-Z]*[a-zA-Z]", "", left).strip(), "the page of the ended run takes its place"
    assert screen.file.getvalue().rpartition("\x1b[?25")[2].startswith("h"), "the cursor is visible again"


@pytest.mark.parametrize("width", [40, 80])
def test_a_run_that_ended_shows_the_whole_id_of_every_item(width):
    ids = ["otter", *(f"convert-the-old-field-notes-of-the-river-to-{format}" for format in ("csv", "json"))]
    items = [ItemState(id, "failed", reason=f"KeyError: {id[-3:]!r}") for id in ids]
    done = ItemState(f"{ids[1]}-and-back", "done")

    shown = plain(final_page(run_of(*items, done), {done.id: None}, 0, width, 40))

    assert [id for id in (*ids, done.id) if any(id in line.split() for line in shown)] == [*ids, done.id]
    assert sum("KeyError: " in line for line in shown) == 3


def test_a_run_that_ended_says_first_what_was_found():
    why = "The heron stands in the reeds, but the page says that it swims. " * 9
    found = (
        Shortfall("true", 1, 5, "It says nothing false.", why, needs=4),
        Shortfall("short", 4, 5, "", why, enough=True),
    )
    problems = tuple(map(str, found))
    otter = ItemState("otter", "rejected", reason=f"draft left problems after attempt 3 of 3: {problems[0]}")
    otter.problems = problems

    shown = plain(final_page(run_of(otter), {}, 0, 100, 40))

    assert shown[1].endswith("draft left problems after attempt 3 of 3")
    assert shown[2].startswith("    true 1/5   The heron stands in the reeds, but")
    assert shown[5].endswith("…"), "the item's own page has the rest"
    assert "short" not in "".join(shown), "it does not stop the item"
    assert plain(final_page(run_of(otter), {}, 0, 100, 8))[2].endswith("…"), "one line when the page would be too long"


@pytest.mark.parametrize(
    "found",
    [
        Shortfall("clear", 2, 5, "A child can follow it.", "It says 1 of 3.", 'a.md: "wades"; b.md: "hunts"', needs=4),
        Shortfall("guide: true", 0, 5, "Nothing\nis false.", 'It says "swims" and "sings".'),
        Shortfall("short", 4, 5, "It is short.", "One word is too many.", enough=True),
    ],
)
def test_a_problem_from_a_rubric_can_be_taken_apart_again(found):
    assert Shortfall.read(str(found)) == found


def test_double_quotes_in_a_criterion_do_not_end_it_early():
    found = Shortfall("clear", 2, 5, 'It says "wades", not "swims".', "It says neither.")
    assert Shortfall.read(str(found)) == dataclasses.replace(found, asks="It says 'wades', not 'swims'.")


def test_a_long_text_whose_characters_take_no_room_is_cut_too():
    assert first_lines("e" + "\u0301" * 2000, 20, 1)[0].endswith("…")


def test_items_that_ended_with_the_same_words_share_a_row():
    items = [ItemState(f"item-{n}", "failed", reason="No key") for n in range(9)]
    items.append(ItemState("other", "failed", reason="KeyError"))

    shown = "\n".join(plain(final_page(run_of(*items), {}, 0, 100, 40)))

    assert shown.count("No key") == shown.count("KeyError") == 1
    assert "! 9 items   failed" in shown
    assert all(item.id in shown for item in items)


def test_a_run_that_was_stopped_says_where_each_item_was():
    cut_off = ItemState("a", earlier_s=95, cut_off=Place("pipe/draft", "writer", 2, 3), cost_usd=0.5)
    page = plain(final_page(run_of(cut_off, ItemState("b")), {}, 0, 100, 40))
    assert re.split(" {2,}", page[1]) == ["· a", "waiting", "1:35", "$0.50", "stopped at writer in draft, attempt 2/3"]
    assert "2 waiting" in page[-1]


def test_items_that_a_stopped_run_did_not_get_to_have_a_row_too():
    earlier = [ItemState(f"item-{n}", earlier_s=9, cost_usd=0.25) for n in range(4)]
    page = plain(final_page(run_of(ItemState("done", "done"), *earlier), {"done": None}, 0, 100, 40))
    assert re.split(" {2,}", page[3]) == ["· 4 items", "waiting", "$1.00"]
    assert page[4].split() == [item.id for item in earlier]


def test_what_a_resumed_run_does_stays_above_the_drawing():
    started = {"pipeline": "pipe", "items": ["a"], "only": []}
    ended = Event("item_ended", 2, "a", data={"status": "done", "reason": None})
    screen = console(terminal=True)

    with _draw(screen, [Event("run_started", 0, data=started), ended, Event("run_ended", 3)]) as show:
        show(Event("run_started", 9, data={**started, "items": [], "changed": ["a\x1b[2J"]}))

    says = "There is nothing left to run. 1 done stays as it is, also after a change of the pipeline, until you name a "
    says += "step to make again, with --redo STEP."
    assert screen.file.getvalue().startswith(f"{says}\nThe folder of a has changed since then.\n")


def test_a_cost_that_is_not_exact_is_told_in_words():
    def last_lines(without_price: list[str], **spent: Any) -> str:
        state = run_of(ItemState("a", "done", cost_usd=0.5, **spent))
        state.without_price = without_price
        return " ".join(plain(final_page(state, {"a": None}, 0, 100))[-3:])

    assert "$0.50+" in (page := last_lines([], some_cost_unknown=True, machines_lost=1))
    assert "1 machine lost   a part of the cost was not reported" in page
    page = last_lines(["some/bird"], some_cost_unknown=True, some_cost_estimated=True)
    assert "≈$0.50+" in page and "≈ by public prices" in page and "no public price for some/bird" in page


def test_errors_that_go_to_a_file_get_there_while_the_display_draws(capsys):
    with _draw(console(terminal=True)) as show:
        show(Event("run_started", 0, data={"pipeline": "pipe", "items": ["a"], "only": []}))
        print("a warning", file=sys.stderr)
    assert capsys.readouterr().err == "a warning\n"


def test_an_output_that_cannot_hold_every_character_gets_the_others(monkeypatch):
    file = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(file, encoding="cp1252"))
    with display() as show:
        show(Event("run_started", 100, data={"pipeline": "pipe", "items": ["蒼鷺", "a"], "only": []}))
        show(Event("item_started", 101, "蒼鷺"))
        show(Event("item_ended", 102, "a", data={"status": "failed", "reason": "KeyError"}))
    sys.stdout.flush()
    assert b"?? running" in b" ".join(file.getvalue().split())
    assert b"1/2 ended  KeyError" in file.getvalue()


def test_a_log_with_forced_colours_still_gets_plain_lines(monkeypatch, capsys):
    monkeypatch.setenv("FORCE_COLOR", "1")
    with display() as show:
        show(Event("run_started", 100, data={"pipeline": "pipe", "items": ["a"], "only": []}))
        show(Event("item_started", 101, "a"))
        for word in ("I'll ", "read ", "the notes."):
            show(Event("text", 101, "a", "pipe", {"text": word}))
        lines = capsys.readouterr().out.splitlines()
        show(Event("run_ended", 102))

    assert [line.split() for line in lines] == [["0:01", "a", "running"]]
    assert "\x1b[?25" not in capsys.readouterr().out, "it does not touch the cursor"


def test_the_progress_of_trials_is_shown_in_a_terminal_and_in_a_log(capsys):
    again = running("a", trials=4, trials_ended=2, retry=1, retrying="Modal is down")
    for item in (running("a", trials=4, trials_ended=2), again):
        assert any("2 of 4 trials ended" in line for line in plain(live_page(run_of(item), 0, 80, 24)))

    retry = {"retry": 1, "retries": 2, "wait_s": 5, "error": "Modal is down"}
    with display() as show:
        show(Event("run_started", 100, data={"pipeline": "pipe", "items": ["a"], "only": []}))
        show(Event("item_started", 100, "a"))
        show(Event("step_started", 100, "a", "pipe"))
        show(Event("solve_started", 100, "a", "pipe", {"agent": "solver", "model": "some/model"}))
        show(Event("trials_ended", 101, "a", "pipe", {"ended": 0, "trials": 2}))
        show(Event("trials_ended", 102, "a", "pipe", {"ended": 1, "trials": 2}))
        show(Event("trials_ended", 103, "a", "pipe", {"ended": 0, "trials": 0}))
        show(Event("retry_started", 103, "a", "pipe", retry))
        show(Event("trials_ended", 108, "a", "pipe", {"ended": 0, "trials": 2}))
        lines = capsys.readouterr().out.splitlines()

    assert [line.split("running")[1].strip() for line in lines] == [
        "",
        "solver",
        "solver  0 of 2 trials ended",
        "solver  1 of 2 trials ended",
        "solver  retry 1: Modal is down",
        "solver  0 of 2 trials ended  retry 1: Modal is down",
    ]


async def test_a_log_names_the_llm_that_is_retried_when_several_are_asked_at_once(world, capsys):
    both_asked, asked_again = asyncio.Event(), asyncio.Event()

    async def weak(request):
        if len(world.requests("weak")) == 1:
            await both_asked.wait()
            raise TransientError("the line is busy")
        asked_again.set()
        return "Yes."

    async def strong(request):
        both_asked.set()
        await asked_again.wait()
        return "No."

    @step
    async def pipeline(ws):
        await asyncio.gather(LLM("weak").ask("Is it a heron?"), LLM("strong").ask("Is it a heron?"))

    world.llm("weak", weak)
    world.llm("strong", strong)
    with display() as show:
        assert (await world.run_one(pipeline, on_event=show)).status == "done"
    lines = [line for line in capsys.readouterr().out.splitlines() if "retry" in line]
    assert [line.split("running")[1].strip() for line in lines] == ["weak  retry 1: the line is busy"]


@pytest.fixture
def says(capsys, monkeypatch) -> Callable[..., bool]:
    monkeypatch.setattr("minicomb.cli.display._LOOK_S", 0.001)

    def says(at: float, *lines: str) -> bool:
        """Whether just these lines come once the clock has reached `at` and stays there."""
        monkeypatch.setattr("minicomb.cli.display.time.time", lambda: at)
        said: list[str] = []
        limit = time.monotonic() + 5
        while len(said) < len(lines) and time.monotonic() < limit:
            time.sleep(0.01)
            said += capsys.readouterr().out.splitlines()
        time.sleep(0.03)
        said += capsys.readouterr().out.splitlines()
        return said == [*lines]

    return says


def test_a_log_says_once_that_a_sandbox_takes_long_to_start(says, capsys):
    run = Event("run_started", 100, data={"pipeline": "pipe", "items": ["a"], "only": []})
    with display() as show:
        attempt = {"attempt": 1, "attempts": 3, "agent": "writer"}
        for event in (run, Event("item_started", 100, "a"), Event("attempt_started", 100, "a", "pipe", data=attempt)):
            show(event)
        capsys.readouterr()
        assert says(109)
        assert says(111, "   0:11  a  running   writer, attempt 1/3  a sandbox starts")
        assert says(399)
        assert says(401, "   5:01  a  running   writer, attempt 1/3  quiet for 5:01  a sandbox starts")
        show(Event("machine_runs", 402, "a", data={"id": "m1", "use": "docker", "options": {}}))
        assert says(500)


def test_a_log_says_when_an_item_goes_quiet_and_again_when_that_is_twice_as_long(says, capsys):
    run = Event("run_started", 100, data={"pipeline": "pipe", "items": ["a", "b"], "only": []})
    step = [Event("item_started", 100, "a"), Event("step_started", 100, "a", "pipe")]
    step += [Event("tool", 100, "a", "pipe", {"text": "bash: make"})]

    assert says(100)
    with display() as show:
        for event in (run, *step):
            show(event)
        capsys.readouterr()
        assert says(399)
        assert says(401, "   5:01  a  running   quiet for 5:01  → bash: make")
        assert says(700)
        assert says(702, "  10:02  a  running   quiet for 10:02  → bash: make")
        show(Event("tool", 703, "a", "pipe", {"text": "bash: ls"}))
        assert says(1002)
        assert says(1004, "  15:04  a  running   quiet for 5:01  → bash: ls")
        show(Event("retry_started", 1005, "a", "pipe", {"retry": 1, "retries": 3, "wait_s": 900, "error": "busy"}))
        capsys.readouterr()
        assert says(1400), "it waits for a retry, which a line said"
    with display([run, *step], item="b") as show:
        show(Event("item_started", 1004, "b"))
        capsys.readouterr()
        assert says(1005), "nobody asked for the other item"


def test_a_log_names_a_step_when_something_happens_in_it_or_nothing_for_a_while(says, capsys, monkeypatch):
    run = Event("run_started", 100, data={"pipeline": "pipe", "items": ["a"], "only": []})
    begin = [Event("item_started", 100, "a"), Event("step_started", 100, "a", "pipe")]
    draft = [Event(kind, 101, "a", "pipe/draft", {"name": "writer.work"}) for kind in ("step_started", "call_reused")]
    photos = Event("step_started", 102, "a", "pipe/photos")
    assert says(103)
    with display() as show:
        for event in (run, *begin, photos):
            show(event)
        assert says(103, "   0:00  a  running", "   0:03  a  running   photos")

    monkeypatch.setattr("minicomb.cli.display._LOOK_S", 60)
    with display() as show:
        for event in (run, *begin, *draft, Event("step_ended", 101, "a", "pipe/draft"), photos):
            show(event)
    assert capsys.readouterr().out == "   0:00  a  running\n", "the draft is only found again"


def test_a_log_begins_with_what_runs_already(capsys):
    run = Event("run_started", 100, data={"pipeline": "pipe", "items": ["a", "b", "c"], "only": []})
    steps = [Event("step_started", 102, "a", path) for path in ("pipe", "pipe/draft")]
    earlier = [run, Event("item_started", 101, "a"), *steps]
    ended = Event("item_ended", 103, "b", data={"status": "failed", "reason": "KeyError"})
    with display([*earlier, ended]) as show:
        show(Event("item_started", 110, "c"))
    assert [line.split() for line in capsys.readouterr().out.splitlines()] == [
        ["0:10", "a", "running", "draft"],
        ["0:10", "c", "running"],
    ]


def test_a_run_that_never_started_leaves_nothing():
    screen = console(terminal=True)
    with pytest.raises(ValueError), _draw(screen):
        raise ValueError
    assert screen.file.getvalue() == ""


def test_where_there_is_no_terminal_following_an_item_tells_each_tool_and_who_uses_it(capsys):
    def reply(item: str, number: int, agent: str) -> list[Event]:
        data = {"agent": agent, "model": "some/model"}
        return [
            Event("reply_started", 102, item, "pipe", data, reply=number),
            Event("tool", 103, item, "pipe", {"text": f"bash: ls {item}\npwd"}, reply=number),
        ]

    run = Event("run_started", 100, data={"pipeline": "pipe", "items": ["a", "b"], "only": []})
    judges = [*reply("a", 2, "judge"), *reply("a", 3, "critic")]
    events = [run, Event("item_started", 101, "a"), *reply("a", 1, "writer"), *reply("b", 1, "writer")]
    events += [judges[0], judges[2], judges[1], judges[3]]  # Both reply at the same time.

    def told(item: str | None, earlier: int = 0) -> list[str]:
        with display(events[:earlier], item=item) as show:
            for event in events[earlier:]:
                show(event)
        return [line for line in capsys.readouterr().out.splitlines() if "→" in line]

    tools = [f"   0:03  a  running   {agent} → bash: ls a pwd" for agent in ("writer", "judge", "critic")]
    assert told("a") == tools
    assert told("a", earlier=8) == tools[1:], "who works already is known"
    assert told(None) == []


def test_where_there_is_no_terminal_following_an_item_tells_each_new_version(capsys):
    def made(at: float, id: str, parent: str | None, before: dict, after: dict, **more) -> Event:
        now = committed(id * 32, kinds_of({*after}, before, after), parent=parent and parent * 32)
        return Event("committed", at, "a", data=dataclasses.asdict(now), **more)

    page, longer = File("page.md", 5, "a"), File("page.md", 9, "b")
    begun = [
        Event("run_started", 100, data={"pipeline": "pipe", "items": ["a"], "only": []}),
        Event("item_started", 100, "a"),
        made(100, "1", None, {}, {"page.md": page}),
        Event("step_started", 100, "a", "pipe"),
        Event("reply_started", 101, "a", "pipe", {"agent": "writer", "model": "some/model"}, reply=1),
    ]
    wrote = made(103, "2", "1", {"page.md": page}, {"page.md": longer, "map.svg": page}, step="pipe", reply=1)
    with display(begun, item="a") as show:
        for event in (wrote, wrote):
            show(event)
    lines = [line for line in capsys.readouterr().out.splitlines() if "version" in line]
    assert lines == ["   0:03  a  running   new version 2222222   writer   + map.svg  ~ page.md"]
