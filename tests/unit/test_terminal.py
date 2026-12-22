"""How the display behaves in a terminal: its size, what an agent may write to it, and what it leaves behind."""

import io
import re
import sys
import unicodedata
from typing import Any

import pytest
from rich.console import Console

from minicomb.cli.display import _draw, _lines, display, render
from minicomb.engine.events import Event, ItemState, RunState


def console(width: int = 100, height: int = 24, *, terminal: bool = False) -> Console:
    return Console(file=io.StringIO(), width=width, height=height, force_terminal=terminal, legacy_windows=False)


def running(id: str, **fields: Any) -> ItemState:
    return ItemState(id, "running", ["pipe", "pipe/draft"], attempt=1, attempts=3, **fields)


@pytest.mark.parametrize("width", [40, 80, 200])
@pytest.mark.parametrize("height", [12, 24, 60])
def test_more_items_than_lines_still_fit_and_the_rest_is_counted(width, height):
    items = [running(f"running-{n}", text="A long line. " * 30, last_at=1 + n % 3 * 499) for n in range(30)]
    items += [ItemState(f"failed-{n}", "failed", reason="The endpoint stayed down. " * 9) for n in range(30)]
    state = RunState("pipe", {item.id: item for item in items})

    lines = _lines(console(), state, 1000, width, height)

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
    items.append(running("in-trials", trials=5, trials_ended=2, last_at=100))
    items += [ItemState(f"done-{n}", "done") for n in range(50)]

    state = RunState("pipe", {item.id: item for item in items})
    shown = [line.plain for line in _lines(console(), state, 1000, 80, 24)]

    first = next(n for n, line in enumerate(shown) if "quieter" in line)
    rows = [("quieter", "quiet for 10:00", "make world"), ("quiet", "quiet for 5:00", "python tool.py --forever")]
    for n, (id, *texts) in enumerate([*rows, ("retried", "retry 1", "endpoint overloaded")]):
        assert id in shown[first + 2 * n]
        assert all(text in shown[first + 2 * n + 1] for text in texts)
    assert "busy-0" in shown[first + 6]
    assert any("2 quiet" in line for line in shown[:first])
    assert any("1 retrying" in line for line in shown[:first])


def test_items_that_all_fit_stay_where_they_are_when_one_is_quiet():
    items = [running("a", last_at=990), running("b", last_at=400), running("c", last_at=990)]
    state = RunState("pipe", {item.id: item for item in items})
    shown = [line.plain for line in _lines(console(), state, 1000, 80, 24)]
    assert [line[2] for line in shown if " draft " in line] == ["a", "b", "c"]
    assert sum("quiet for" in line for line in shown) == 1


def test_nothing_an_agent_writes_can_change_the_terminal():
    hostile = "\x1b[2J\x1b]0;title\x07\x9b2J\r\u202eabc [/b] [red]蒼鷺 👩\u200d🚀 ❤\ufe0f\ud800\x00 " * 3
    items = [
        running("text" + hostile, text=hostile),
        running("retry", retrying=hostile),
        running("problem", problems=(hostile,)),
        ItemState("reason", "rejected", reason=hostile),
    ]
    screen = console(80)

    screen.print(render(RunState("pipe", {item.id: item for item in items}), now=0))

    shown = screen.file.getvalue()
    assert shown.count("[/b] [red]蒼鷺") >= 4
    assert [c for c in shown if unicodedata.category(c)[0] == "C" and c != "\n"] == []


def test_a_long_line_is_shown_where_the_agent_is_writing():
    item = running("a", text="The heron stands still for hours. " * 9 + "Then it strikes.")
    lines = _lines(console(), RunState("pipe", {"a": item}), 0, 80)
    assert "Then it strikes." in lines[-1].plain


def test_a_cost_that_may_be_too_low_does_not_look_exact():
    known = running("known", started_at=1, cost_usd=0.25)
    partly = running("partly", started_at=1, cost_usd=0.05, some_cost_unknown=True)
    unknown = running("unknown", started_at=1, some_cost_unknown=True)
    large = running("large", started_at=1, cost_usd=1234.5, some_cost_unknown=True)

    def rows(*items: ItemState) -> list[str]:
        """The run's row, and one for each item."""
        state = RunState("pipe", {item.id: item for item in items}, started_at=1)
        return [line.plain for line in _lines(console(), state, 66, 80) if "1:05" in line.plain]

    def ends_with(rows: list[str], *costs: str) -> bool:
        return all(row.endswith(f"  {cost}") for row, cost in zip(rows, costs, strict=True))

    assert ends_with(rows(known, partly, unknown), "$0.30+", "$0.25", "$0.05+", "$ ?")
    assert ends_with(rows(unknown), "$ ?", "$ ?")
    assert ends_with(rows(known), "$0.25", "$0.25")
    assert ends_with(rows(large), "$1,234.50+", "$1,234.50+")
    every_row = rows(known, partly, unknown) + rows(unknown) + rows(known)
    assert len({row.index("1:05") for row in every_row}) == 1, "nothing moves when a cost becomes known or unknown"


def test_a_summary_stays_in_the_terminal_with_every_item_that_failed():
    ids = [f"item-{n}" for n in range(40)]
    screen = console(height=12, terminal=True)

    with _draw(screen) as show:
        show(Event("run_started", 0, data={"pipeline": "pipe", "items": ids, "only": []}))
        for id in ids[:-1]:
            show(Event("item_started", 1, id))
            show(Event("item_ended", 2, id, data={"status": "failed", "reason": "KeyError"}))
        show(Event("run_ended", 3))

    left = screen.file.getvalue().rpartition("\x1b[2K")[2]
    assert [id for id in ids if re.search(rf"{id}\b", left)] == ids[:-1]
    assert "1 item left" in left
    assert left.endswith("\x1b[?25h"), "the cursor is visible again"


@pytest.mark.parametrize("width", [40, 80])
def test_the_summary_has_the_whole_id_of_every_item_that_ended_badly(width):
    ids = ["otter", *(f"convert-the-old-field-notes-of-the-river-to-{format}" for format in ("csv", "json"))]
    state = RunState("pipe", {id: ItemState(id, "failed", reason="KeyError: 'habitat'") for id in ids})
    screen = console(width)

    screen.print(render(state, now=0))

    shown = "".join(line.strip() for line in screen.file.getvalue().splitlines())
    assert [id for id in ids if id in shown] == ids
    assert shown.count("KeyError: 'habitat'") == 3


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
    assert b"1 failed" in file.getvalue()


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
        lines = _lines(console(), RunState("pipe", {"a": item}), 0, 80)
        assert any("2 of 4 trials ended" in line.plain for line in lines)

    retry = {"retry": 1, "retries": 2, "wait_s": 5, "error": "Modal is down"}
    with display() as show:
        show(Event("run_started", 100, data={"pipeline": "pipe", "items": ["a"], "only": []}))
        show(Event("item_started", 100, "a"))
        show(Event("trials_ended", 101, "a", "pipe", {"ended": 0, "trials": 2}))
        show(Event("trials_ended", 102, "a", "pipe", {"ended": 1, "trials": 2}))
        show(Event("trials_ended", 103, "a", "pipe", {"ended": 0, "trials": 0}))
        show(Event("retry_started", 103, "a", "pipe", retry))
        show(Event("trials_ended", 108, "a", "pipe", {"ended": 0, "trials": 2}))
        lines = capsys.readouterr().out.splitlines()

    assert [line.split("running")[1].strip() for line in lines] == [
        "",
        "0 of 2 trials ended",
        "1 of 2 trials ended",
        "retry 1: Modal is down",
        "0 of 2 trials ended  retry 1: Modal is down",
    ]


def test_a_run_that_never_started_leaves_nothing():
    screen = console(terminal=True)
    with pytest.raises(ValueError), _draw(screen):
        raise ValueError
    assert screen.file.getvalue() == ""
