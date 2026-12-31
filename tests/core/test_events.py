"""The run state that events add up to."""

from typing import Any

import pytest

from minicomb.engine.events import Event, fold


def event(kind: Any, at: float = 0, item: str | None = None, step: str | None = None, **data: Any) -> Event:
    return Event(kind, at, item, step, data)


def test_items_go_from_waiting_to_how_they_ended():
    state = fold(
        [
            event("run_started", 100, pipeline="field_guide", items=["a", "b", "c", "d", "e"], only=[]),
            event("item_started", 101, "a"),
            event("item_started", 102, "b"),
            event("item_started", 103, "c"),
            event("item_started", 104, "d"),
            event("item_ended", 110, "a", status="done", reason=None),
            event("item_ended", 120, "b", status="rejected", reason="still too vague"),
            event("item_ended", 130, "c", status="failed", reason="the endpoint stayed down"),
        ]
    )

    assert state.pipeline == "field_guide"
    assert {id: item.status for id, item in state.items.items()} == {
        "a": "done",
        "b": "rejected",
        "c": "failed",
        "d": "running",
        "e": "waiting",
    }
    assert state.items["b"].reason == "still too vague"
    assert (state.items["a"].started_at, state.items["a"].ended_at) == (101, 110)
    assert (state.items["d"].started_at, state.items["d"].ended_at) == (104, None)
    assert (state.started_at, state.ended_at) == (100, None)

    state.apply(event("run_ended", 140))
    assert state.ended_at == 140


def test_steps_are_all_those_running_now_in_the_order_they_started():
    state = fold([event("run_started", pipeline="pipe", items=["a"], only=[]), event("item_started", item="a")])
    seen = []
    for kind, step in (
        ("step_started", "pipe"),
        ("step_started", "pipe/draft"),
        ("step_started", "pipe/draft#2"),
        ("step_ended", "pipe/draft"),
        ("step_ended", "pipe/draft#2"),
        ("step_ended", "pipe"),
    ):
        state.apply(event(kind, item="a", step=step, **({"outcome": "done"} if kind == "step_ended" else {})))
        seen.append(list(state.items["a"].steps))

    assert seen == [
        ["pipe"],
        ["pipe", "pipe/draft"],
        ["pipe", "pipe/draft", "pipe/draft#2"],
        ["pipe", "pipe/draft#2"],
        ["pipe"],
        [],
    ]


def test_an_item_shows_its_last_loop_and_what_the_agent_wrote_in_this_reply():
    written = [f"{n:05}\n" * 200 for n in range(3)]
    state = fold(
        [
            event("run_started", pipeline="pipe", items=["a"], only=[]),
            event("item_started", item="a"),
            event("step_started", item="a", step="pipe"),
            event("step_started", item="a", step="pipe/draft"),
            event("call_reused", item="a", step="pipe/draft", name="writer.work"),
            event("attempt_started", item="a", step="pipe/draft", attempt=1, attempts=3, agent="writer"),
            event("reply_started", item="a", step="pipe/draft", agent="writer"),
            *(event("text", item="a", step="pipe/draft", text=text) for text in written),
        ]
    )
    item = state.items["a"]
    assert item.text == "".join(written)[-2000:]
    assert item.reused == 1

    state.apply(event("checks_ended", item="a", step="pipe/draft", passed=False, problems=["plan.md is missing"]))
    state.apply(event("attempt_started", item="a", step="pipe/draft", attempt=2, attempts=3, agent="writer"))
    state.apply(event("reply_started", item="a", step="pipe/draft", agent="writer"))
    state.apply(event("text", item="a", step="pipe/draft", text="Again."))
    assert (item.attempt, item.attempts, item.text) == (2, 3, "Again.")
    assert item.problems == ("plan.md is missing",), "the agent is working on them"

    state.apply(event("checks_ended", item="a", step="pipe/draft", passed=True, problems=[]))
    state.apply(event("step_ended", item="a", step="pipe/draft", outcome="done"))
    state.apply(event("step_started", item="a", step="pipe/review"))
    assert item.problems == ()
    assert (item.attempt, item.attempts) == (0, 0), "the new step has had no loop yet"


def test_a_retry_is_shown_until_it_ends_and_uses_no_attempt():
    state = fold(
        [
            event("run_started", pipeline="pipe", items=["a"], only=[]),
            event("item_started", item="a"),
            event("attempt_started", item="a", step="pipe", attempt=1, attempts=3, agent="writer"),
            event("retry_started", item="a", step="pipe", retry=1, retries=3, wait_s=5, error="rate limited"),
            event("retry_started", item="a", step="pipe", retry=2, retries=3, wait_s=10, error="overloaded"),
        ]
    )
    item = state.items["a"]
    assert (item.retrying, item.retry) == ("overloaded", 2)

    state.apply(event("retry_ended", item="a", step="pipe"))
    assert (item.retrying, item.retry) == (None, 0)
    state.apply(event("retry_started", item="a", step="pipe", retry=1, retries=3, wait_s=5, error="rate limited"))
    assert (item.retry, item.retries) == (1, 3), "the retry of this operation, and all of them"
    assert (item.attempt, item.attempts) == (1, 3)


def test_tokens_and_cost_add_up_for_the_item_and_the_run():
    state = fold(
        [
            event("run_started", pipeline="pipe", items=["a", "b"], only=[]),
            event("usage", item="a", step="pipe", input_tokens=100, output_tokens=20, cost_usd=0.25),
            event("usage", item="a", step="pipe", input_tokens=10, output_tokens=5, cost_usd=None),
            event("usage", item="b", step="pipe", input_tokens=1000, output_tokens=200, cost_usd=0.5),
        ]
    )

    assert state.items["a"].tokens == 135
    assert state.items["a"].cost_usd == pytest.approx(0.25)
    assert state.tokens == 1335
    assert state.cost_usd == pytest.approx(0.75)


def test_a_resumed_run_starts_the_items_it_names_again_and_keeps_what_was_spent():
    state = fold(
        [
            event("run_started", 100, pipeline="pipe", items=["a", "b"], only=[]),
            event("item_started", 101, "a"),
            event("item_ended", 102, "a", status="done", reason=None),
            event("item_started", 103, "b"),
            event("step_started", 103, "b", "pipe"),
            event("attempt_started", 103, "b", "pipe", attempt=2, attempts=3, agent="writer"),
            event("text", 104, "b", "pipe", text="Working."),
            event("usage", 105, "b", "pipe", input_tokens=100, output_tokens=20, cost_usd=0.25),
            event("checks_ended", 106, "b", "pipe", passed=False, problems=["plan.md is missing"]),
            event("retry_started", 107, "b", "pipe", retry=1, retries=3, wait_s=5, error="overloaded"),
            event("item_ended", 108, "b", status="failed", reason="overloaded"),
            event("run_ended", 109),
            event("run_started", 200, pipeline="pipe", items=["b"], only=[]),
        ]
    )

    assert state.ended_at is None, "the run is going again"
    assert state.items["a"].status == "done"
    item = state.items["b"]
    assert (item.status, item.steps, item.attempt, item.attempts) == ("waiting", [], 0, 0)
    assert (item.retrying, item.text, item.problems, item.reason, item.ended_at) == (None, "", (), None, None)
    assert (item.tokens, item.cost_usd) == (120, 0.25), "money already spent on the item still counts"


def test_an_unknown_event_changes_nothing():
    events = [event("run_started", 1, pipeline="pipe", items=["a"], only=[]), event("item_started", 2, "a")]
    state = fold(events)

    state.apply(event("moon_phase", 3, "a", "pipe", phase="full"))
    state.apply(event("moon_phase", 4))

    assert state == fold(events)
