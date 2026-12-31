"""The page of a run in a terminal and its lines in a log: what comes first, what an agent may write to them, and how
wide and high the page gets."""

import dataclasses
import io
import re
import sys
import time
import unicodedata
from typing import Any

import pytest
from rich.console import Console
from rich.text import Text

from minicomb.cli.display import _draw, display
from minicomb.cli.run_page import final_page, live_page
from minicomb.cli.text import last_said
from minicomb.engine.events import Event, ItemState, RunState
from minicomb.engine.shortfall import Shortfall


def console(width: int = 100, *, terminal: bool = False) -> Console:
    return Console(file=io.StringIO(), width=width, height=24, force_terminal=terminal, legacy_windows=False)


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


def test_with_many_items_those_that_may_need_a_look_come_first():
    items = [running(f"busy-{n}", text="→ bash: ls", last_at=990) for n in range(50)]
    items.insert(20, running("retried", last_at=980, retrying="endpoint overloaded", retry=1))
    items.insert(30, running("quiet", text="→ bash: python tool.py --forever", last_at=700))
    items.insert(40, running("quieter", text="→ bash: make world", last_at=400))
    items.append(running("in-trials", told="2 of 5 trials ended", waits_outside=True, last_at=100))
    items += [ItemState(f"done-{n}", "done") for n in range(50)]

    shown = plain(live_page(run_of(*items), 1000, 80, 24))

    first = next(n for n, line in enumerate(shown) if "quieter" in line)
    rows = [("quieter", "quiet for 10:00", "make world"), ("quiet", "quiet for 5:00", "→ bash: python tool")]
    for n, (id, *texts) in enumerate([*rows, ("retried", "retry 1", "endpoint overloaded")]):
        assert all(text in shown[first + n] for text in (id, *texts))
    assert "busy-0" in shown[first + 3]
    assert "1 retrying   ◷ 2 quiet" in shown[-1]
    assert not any("done-" in line for line in shown), "they are only counted"


def test_items_that_ended_with_the_same_words_share_a_row():
    items = [ItemState(f"item-{n}", "failed", reason="No key", cost_usd=0.5, ended_at=n) for n in range(40)]
    items += [ItemState("other", "failed", reason="KeyError", ended_at=20), running("busy")]

    for lines in (live_page(run_of(*items), 1000, 100, 24), final_page(run_of(*items), {}, 1000, 100, 24)):
        shown = "\n".join(plain(lines))
        assert shown.count("No key") == shown.count("KeyError") == 1
        assert re.search(r"! 40 items +failed +\$20\.00", shown)
        assert shown.count("item-") + sum(map(int, re.findall(r"… (\d+) more\n", shown))) == 40


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("I see.\n→ bash: cd /work && set -e; ls\n", "→ bash: ls"),
        ("→ bash: N=$(grep -c foo a.txt); echo $N", "→ bash: N=$(grep -c foo a.txt); echo $N"),
        ('{"clear": {"why": "It names', "writing its answer"),
        ('I will set "node": ">=22" and run it.', 'I will set "node": ">=22" and run it.'),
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
    writing = running("a", agent="writer", text="I see.\n→ bash: ls\n", problems=(clear, short))
    checking = running("b", checking=True, text="Done.")
    starting = running("c", agent="writer")

    _, *rows = plain(live_page(run_of(writing, checking, starting), 0, 100, 24))[:7]

    assert rows[0].endswith("writer in draft, attempt 1/3   1 problem: clear 2/5"), "short has the points it needs"
    assert rows[1] == "    → bash: ls"
    assert rows[2].endswith("checks in draft, attempt 1/3")
    assert rows[3] == "    the checks are running"
    assert rows[5] == "    a sandbox starts"


def test_a_cost_that_may_be_too_low_does_not_look_exact():
    known = running("a", started_at=1, cost_usd=0.25)
    partly = running("b", started_at=1, cost_usd=0.05, some_cost_unknown=True)
    unknown = running("c", started_at=1, some_cost_unknown=True)
    small = running("d", started_at=1, cost_usd=0.0042)
    estimated = running("e", started_at=1, cost_usd=0.5, some_cost_estimated=True)

    def costs(*items: ItemState) -> list[str]:
        """One for each item, and the run's."""
        return re.findall(r"1:05 +(\$ \?|≈?\$\S+)", "\n".join(plain(live_page(run_of(*items), 66, 80, 24))))

    assert costs(known, partly, unknown) == ["$0.25", "$0.050+", "$ ?", "$0.30+"]
    assert costs(unknown) == ["$ ?", "$ ?"]
    assert costs(small) == ["$0.004", "$0.004"], "what is cheap does not look free"
    assert costs(known, estimated) == ["$0.25", "≈$0.50", "≈$0.75"]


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


def test_a_run_that_ended_shows_the_whole_id_of_every_item():
    ids = ["otter", *(f"convert-the-old-field-notes-of-the-river-to-{format}" for format in ("csv", "json"))]
    items = [ItemState(id, "failed", reason=f"KeyError: {id[-3:]!r}") for id in ids]
    done = ItemState(f"{ids[1]}-and-back", "done")

    shown = plain(final_page(run_of(*items, done), {done.id: None}, 0, 40, 40))

    assert [id for id in (*ids, done.id) if any(id in line.split() for line in shown)] == [*ids, done.id]


def test_a_run_that_ended_says_first_what_was_found():
    problems = (
        str(Shortfall("true", 1, 5, "It says nothing false.", "The page says that a heron swims.", needs=4)),
        str(Shortfall("short", 4, 5, "", "One word is too many.", enough=True)),
    )
    otter = ItemState("otter", "rejected", reason=f"draft left problems after attempt 3 of 3: {problems[0]}")
    otter.problems = problems

    shown = plain(final_page(run_of(otter), {}, 0, 100, 40))

    assert shown[1].endswith("draft left problems after attempt 3 of 3")
    assert shown[2] == "    true 1/5   The page says that a heron swims."
    assert "short" not in "".join(shown), "it does not stop the item"


@pytest.mark.parametrize(
    "found",
    [
        Shortfall("clear", 2, 5, "A child can follow it.", "It says 1 of 3.", 'a.md: "wades"; b.md: "hunts"', needs=4),
        Shortfall("guide: true", 0, 5, "Nothing\nis false.", 'It says "swims" and "sings".'),
        Shortfall("short", 4, 5, 'It is "short".', "One word is too many.", enough=True),
    ],
)
def test_a_problem_from_a_rubric_can_be_taken_apart_again(found):
    asks = found.asks.replace('"', "'")  # A double quote would end it early.
    assert Shortfall.read(str(found)) == dataclasses.replace(found, asks=asks)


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
    assert capsys.readouterr().out == "   0:01  a  running\n"


def test_what_a_service_tells_is_shown_in_a_terminal_and_in_a_log(capsys):
    page = plain(live_page(run_of(running("a", told="2 of 4 trials ended")), 0, 80, 24))
    assert any("2 of 4 trials ended" in line for line in page)

    with display() as show:
        show(Event("run_started", 100, data={"pipeline": "pipe", "items": ["a"], "only": []}))
        show(Event("item_started", 100, "a"))
        show(Event("service_started", 100, "a", "pipe", {"agent": "solver", "model": "some/model"}))
        show(Event("service_told", 102, "a", "pipe", {"text": "0 of 2 trials ended"}))
        show(Event("service_told", 102, "a", "pipe", {"text": "1 of 2 trials ended"}))
    assert capsys.readouterr().out.endswith(
        "solver  0 of 2 trials ended\n   0:02  a  running   solver  1 of 2 trials ended\n"
    )


def test_a_log_says_when_an_item_goes_quiet_and_again_when_that_is_twice_as_long(capsys, monkeypatch):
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

    monkeypatch.setattr("minicomb.cli.display._LOOK_S", 0.001)
    assert says(100)
    with display() as show:
        show(Event("run_started", 100, data={"pipeline": "pipe", "items": ["a"], "only": []}))
        show(Event("item_started", 100, "a"))
        show(Event("step_started", 100, "a", "pipe"))
        show(Event("tool", 100, "a", "pipe", {"text": "bash: make"}))
        capsys.readouterr()
        assert says(399)
        assert says(401, "   5:01  a  running   quiet for 5:01  → bash: make")
        assert says(700)
        assert says(702, "  10:02  a  running   quiet for 10:02  → bash: make")
        show(Event("tool", 703, "a", "pipe", {"text": "bash: ls"}))
        assert says(1002)
        assert says(1004, "  15:04  a  running   quiet for 5:01  → bash: ls")


def test_where_there_is_no_terminal_following_an_item_tells_each_tool_and_who_uses_it(capsys):
    def reply(item: str, number: int, agent: str) -> list[Event]:
        data = {"agent": agent, "model": "some/model"}
        return [
            Event("reply_started", 102, item, "pipe", data, reply=number),
            Event("tool", 103, item, "pipe", {"text": f"bash: ls {item}\npwd"}, reply=number),
        ]

    run = Event("run_started", 100, data={"pipeline": "pipe", "items": ["a", "b"], "only": []})
    judge, critic = reply("a", 2, "judge"), reply("a", 3, "critic")
    with display([run, Event("item_started", 101, "a")], item="a") as show:
        for event in (*reply("a", 1, "writer"), *reply("b", 1, "writer"), judge[0], critic[0], judge[1], critic[1]):
            show(event)
    lines = [line for line in capsys.readouterr().out.splitlines() if "→" in line]
    assert lines == [f"   0:03  a  running   {agent} → bash: ls a pwd" for agent in ("writer", "judge", "critic")]
