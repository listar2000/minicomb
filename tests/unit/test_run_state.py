"""Details of the run state that the core suite does not reach."""

from typing import Any

from minicomb.events import Event, fold


def event(kind: Any, item: str | None = None, step: str | None = None, **data: Any) -> Event:
    return Event(kind, 0, item, step, data)


def started(*ids: str) -> list[Event]:
    run = event("run_started", pipeline="pipe", items=list(ids), only=[])
    return [run, *(event("item_started", id) for id in ids)]


def test_steps_that_write_at_once_do_not_mix_their_text():
    state = fold(
        [
            *started("a"),
            event("step_started", "a", "pipe/draft"),
            event("step_started", "a", "pipe/draft#2"),
            event("turn_started", "a", "pipe/draft", agent="writer"),
            event("text", "a", "pipe/draft", text="The heron "),
            event("turn_started", "a", "pipe/draft#2", agent="writer"),
            event("text", "a", "pipe/draft#2", text="A river "),
            event("text", "a", "pipe/draft", text="stands still"),
            event("text", "a", "pipe/draft#2", text="runs by."),
        ]
    )
    item = state.items["a"]
    assert item.text == "A river runs by."

    state.apply(event("turn_started", "a", "pipe/draft", agent="writer"))
    state.apply(event("text", "a", "pipe/draft", text="It waits."))
    state.apply(event("text", "a", "pipe/draft#2", text=" It is cold."))
    assert item.text == "It waits.", "the turn that started last"

    state.apply(event("step_ended", "a", "pipe/draft", outcome="done"))
    assert item.text == "A river runs by. It is cold."


def test_an_item_shows_the_attempt_and_the_retry_of_a_step_that_still_runs():
    state = fold(
        [
            *started("a"),
            event("step_started", "a", "pipe"),
            event("step_started", "a", "pipe/draft"),
            event("step_started", "a", "pipe/draft#2"),
            event("attempt_started", "a", "pipe/draft", attempt=1, attempts=3, agent="writer"),
            event("attempt_started", "a", "pipe/draft#2", attempt=2, attempts=3, agent="writer"),
            event("retry_started", "a", "pipe/draft", retry=1, retries=3, wait_s=5, error="rate limited"),
            event("retry_started", "a", "pipe/draft#2", retry=2, retries=3, wait_s=5, error="overloaded"),
        ]
    )
    item = state.items["a"]
    assert (item.attempt, item.retrying, item.retry) == (2, "overloaded", 2)

    state.apply(event("retry_started", "a", "pipe/draft", retry=2, retries=3, wait_s=5, error="rate limited"))
    assert (item.retrying, item.retry) == ("rate limited", 2), "the retry that started last"

    state.apply(event("retry_ended", "a", "pipe/draft"))
    assert (item.retrying, item.retry) == ("overloaded", 2), "the other step still waits"
    state.apply(event("retry_started", "a", "pipe/draft", retry=1, retries=3, wait_s=5, error="rate limited"))

    state.apply(event("step_ended", "a", "pipe/draft#2", outcome="done"))
    assert item.attempt == 1

    state.apply(event("step_ended", "a", "pipe/draft", outcome="failed"))
    assert (item.retrying, item.retry) == (None, 0), "its step gave up without a `retry_ended`"
    assert (item.attempt, item.attempts) == (0, 0), "the outer step has had no loop yet"


def test_an_attempt_belongs_to_the_step_whose_loop_it_is():
    state = fold(
        [
            *started("a"),
            event("step_started", "a", "pipe"),
            event("attempt_started", "a", "pipe", attempt=3, attempts=3, agent="writer"),
            event("step_started", "a", "pipe/photos"),
        ]
    )
    item = state.items["a"]
    assert (item.attempt, item.attempts) == (0, 0), "the inner step has had no loop yet"

    state.apply(event("attempt_started", "a", "pipe", attempt=1, attempts=2, agent="reviewer"))
    assert (item.attempt, item.attempts) == (1, 2), "a loop runs beside the inner step"


def test_problems_go_when_their_step_ends():
    state = fold(
        [
            *started("a"),
            event("step_started", "a", "pipe"),
            event("step_started", "a", "pipe/draft"),
            event("checks_ended", "a", "pipe/draft", passed=False, problems=["the title is missing"]),
            event("step_ended", "a", "pipe/draft", outcome="rejected"),
            event("step_started", "a", "pipe/photos"),
        ]
    )
    assert state.items["a"].problems == (), "the pipeline caught the rejection, and the next agent has another task"


def test_the_text_of_a_turn_that_is_retried_is_not_shown_twice():
    state = fold(
        [
            *started("a"),
            event("turn_started", "a", "pipe", agent="writer"),
            event("text", "a", "pipe", text="The heron "),
            event("retry_started", "a", "pipe", retry=1, retries=3, wait_s=5, error="cut off"),
            event("retry_ended", "a", "pipe"),
            event("text", "a", "pipe", text="The heron stands still."),
        ]
    )
    assert state.items["a"].text == "The heron stands still."


def test_a_tool_is_a_line_of_its_own_in_the_text():
    state = fold(
        [
            *started("a"),
            event("text", "a", "pipe", text="I'll look."),
            event("tool", "a", "pipe", text="Bash: ls\n  images/"),
            event("text", "a", "pipe", text="Found it."),
        ]
    )
    assert state.items["a"].text.splitlines() == ["I'll look.", "→ Bash: ls images/", "Found it."]


def test_items_that_were_cut_off_wait_to_run_again():
    cancelled = fold([*started("a", "b"), event("item_ended", "a", status="done", reason=None), event("run_ended")])
    assert (cancelled.count("done"), cancelled.count("running"), cancelled.count("waiting")) == (1, 0, 1)

    died = fold([*started("a", "b"), event("run_started", pipeline="pipe", items=["a"], only=["a"])])
    assert died.count("running") == 0, "no process works on b any more"
