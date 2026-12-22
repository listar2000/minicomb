"""What the display shows of a run. These tests look for the information, not for its layout."""

import io
import re

from rich.console import Console

from minicomb.cli import render
from minicomb.events import ItemState, RunState

START = 1_000_000.0


def drawn(state: RunState, *, now: float = START + 60, width: int = 100) -> str:
    console = Console(file=io.StringIO(), width=width, color_system=None, legacy_windows=False)
    console.print(render(state, now=now))
    return console.file.getvalue()


def run_of(*items: ItemState, ended_at: float | None = None) -> RunState:
    return RunState("hard_task", {item.id: item for item in items}, started_at=START, ended_at=ended_at)


def shows_count(text: str, count: int, status: str) -> bool:
    return re.search(rf"\b{count}\s+{status}\b|\b{status}\W+{count}\b", text) is not None


def test_the_run_shows_its_counts_time_tokens_and_cost():
    statuses = ["done"] * 5 + ["rejected"] * 4 + ["failed"] * 1 + ["running"] * 3 + ["waiting"] * 2
    items = [ItemState(f"item-{n}", status, started_at=START) for n, status in enumerate(statuses)]
    items[0].tokens, items[0].cost_usd = 600, 3.0
    items[1].tokens, items[1].cost_usd = 321, 0.41

    text = drawn(run_of(*items), now=START + 845)

    assert "hard_task" in text
    assert re.search(r"\b15\b", text), "the number of items is missing"
    for status, count in (("done", 5), ("rejected", 4), ("failed", 1), ("running", 3), ("waiting", 2)):
        assert shows_count(text, count, status), f"{count} {status} is not shown in:\n{text}"
    assert "14:05" in text
    assert "921" in text
    assert "3.41" in text

    ended = run_of(ItemState("a", "done", started_at=START, ended_at=START + 845), ended_at=START + 845)
    assert "14:05" in drawn(ended, now=START + 9 * 24 * 3600), "the time stops when the run ends"


def test_a_running_item_shows_its_steps_attempt_time_and_last_line():
    steps = ["hard_task", "hard_task/draft"]
    writing = ItemState("s3-lifecycle", "running", steps, attempt=2, attempts=3, started_at=START)
    writing.text = "I read the tests.\nI'll fix the verifier [/logs] so that it [bold]compares the object.\x1b[2J\n"
    steps = ["hard_task", "hard_task/left", "hard_task/right"]
    forked = ItemState("sqs-replay", "running", steps, started_at=START + 50)

    text = drawn(run_of(writing, forked), now=START + 250)

    for part in ("s3-lifecycle", "draft", "2/3", "4:10", "sqs-replay", "left", "right", "3:20"):
        assert part in text
    assert "I'll fix the verifier [/logs] so that it [bold]compares the object." in text, "it is not markup"
    assert "I read the tests." not in text
    assert "\x1b" not in text, "an agent could otherwise clear the terminal"


def test_an_item_being_retried_shows_the_error_instead_of_its_text():
    item = ItemState("sqs-replay", "running", ["hard_task"], attempt=1, attempts=3, started_at=START)
    item.text = "Let me look at the queue."
    item.retrying, item.retry, item.retries = "endpoint overloaded", 2, 7

    text = drawn(run_of(item))

    assert re.search(r"retry\W*2\b.*endpoint overloaded", text)
    assert "Let me look at the queue." not in text


def test_rejected_and_failed_items_are_listed_with_their_reasons():
    rejected = ItemState("dynamo-ttl", "rejected", reason="still too easy after three rounds")
    failed = ItemState("kms-rotate", "failed", reason="KeyError: 'region'")

    text = drawn(run_of(rejected, failed, ItemState("a", "running", started_at=START)))

    for item in (rejected, failed):
        assert any(item.id in line and item.reason in line for line in text.splitlines()), text


def test_a_narrow_terminal_still_shows_what_matters():
    running = ItemState("s3-lifecycle", "running", ["hard_task/draft"], attempt=2, attempts=3, started_at=START)
    running.text = "I'll fix the verifier so that it compares the restored object with the original. " * 3
    rejected = ItemState("dynamo-ttl", "rejected", reason="still too easy after three rounds of hardening")

    text = " ".join(drawn(run_of(running, rejected), width=40).split())

    for part in ("s3-lifecycle", "2/3", "I'll fix", "dynamo-ttl", "still too"):
        assert part in text
    assert shows_count(text, 1, "running")
    assert shows_count(text, 1, "rejected")


def test_with_many_items_it_lists_only_those_running_or_in_trouble():
    running = [ItemState(f"running-{n}", "running", ["hard_task/draft"], started_at=START) for n in range(12)]
    rejected = [ItemState(f"rejected-{n}", "rejected", reason=f"reason {n}") for n in range(12)]
    quiet = [ItemState(f"quiet-{n}", "done" if n % 2 else "waiting") for n in range(1000)]

    text = drawn(run_of(*quiet, *running, *rejected))

    for item in (*running, *rejected):
        assert re.search(rf"\b{item.id}\b", text), f"{item.id} is missing"
    assert shows_count(text, 500, "done")
    assert shows_count(text, 500, "waiting")
    assert "quiet-" not in text
