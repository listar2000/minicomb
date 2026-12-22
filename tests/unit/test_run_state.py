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
    assert state.items["a"].text == "A river runs by."

    state.apply(event("step_ended", "a", "pipe/draft#2", outcome="done"))
    state.apply(event("text", "a", "pipe/draft", text=" for hours."))
    assert state.items["a"].text == "The heron stands still for hours."


def test_items_that_were_cut_off_wait_to_run_again():
    cancelled = fold([*started("a", "b"), event("item_ended", "a", status="done", reason=None), event("run_ended")])
    assert (cancelled.count("done"), cancelled.count("running"), cancelled.count("waiting")) == (1, 0, 1)

    died = fold([*started("a", "b"), event("run_started", pipeline="pipe", items=["a"], only=["a"])])
    assert died.count("running") == 0, "no process works on b any more"
