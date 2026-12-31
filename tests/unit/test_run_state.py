"""Details of the run state that the core suite does not reach."""

from dataclasses import replace
from typing import Any

import pytest

from minicomb import Agent, check, step
from minicomb.engine.record.events import Event, Place, RunState, fold
from minicomb.errors import TransientError
from tests.support.world import queued


def event(
    kind: Any,
    item: str | None = None,
    step: str | None = None,
    *,
    call: str | None = None,
    reply: int | None = None,
    **data: Any,
) -> Event:
    return Event(kind, 0, item, step, data, call, reply)


def started(*ids: str) -> list[Event]:
    return [*queued(*ids), *(event("item_started", id) for id in ids)]


def test_problems_last_until_their_step_ends_or_their_item_starts_again():
    state = fold(
        [
            *started("a"),
            event("step_started", "a", "pipe"),
            event("step_started", "a", "pipe/draft"),
            event("checks_ended", "a", "pipe/draft", passed=False, problems=["the title is missing"]),
        ]
    )
    item = state.items["a"]
    assert item.problems == ("the title is missing",)
    state.apply(event("step_ended", "a", "pipe/draft", outcome="rejected"))
    assert item.problems == (), "the pipeline caught the rejection, and the next agent has another task"

    state.apply(event("item_ended", "a", status="rejected", reason="too thin", problems=["it has no photo"]))
    assert item.problems == ("it has no photo",)
    state.apply(event("item_started", "a"))
    assert item.problems == ()


def test_what_an_item_shows_belongs_to_one_of_the_replies_that_go_on_in_a_step():
    def of(call: str | None, reply: int, kind: str, **data: Any) -> Event:
        return event(kind, "a", "pipe", call=call, reply=reply, **data)

    def attempt(agent: str, reply: int, number: int) -> list[Event]:
        call = f"{agent}.work"
        started = event("attempt_started", "a", "pipe", call=call, attempt=number, attempts=3, agent=agent)
        return [started, of(call, reply, "reply_started", agent=agent), of(call, reply, "text", text=f"I am {agent}.")]

    def retry(call: str, reply: int) -> Event:
        return of(call, reply, "retry_started", retry=1, retries=3, wait_s=5, error=f"{call} broke off")

    def tells(call: str, reply: int, text: str) -> Event:
        return of(call, reply, "service_told", text=text)

    state = fold([*started("a"), event("step_started", "a", "pipe")])
    item = state.items["a"]
    for events, shown in [
        ([*attempt("heron", 1, 2), *attempt("owl", 2, 1)], ("owl", 1, "I am owl.", None, "")),
        ([retry("heron.work", 1)], ("heron", 2, "", "heron.work broke off", "")),
        ([of(None, 3, "reply_started", agent="namer")], ("heron", 2, "", "heron.work broke off", "")),
        ([retry("owl.work", 2)], ("owl", 1, "", "owl.work broke off", "")),
        ([of("owl.work", 2, "retry_ended")], ("heron", 2, "", "heron.work broke off", "")),
        ([of("heron.work", 1, "retry_ended")], ("namer", 0, "", None, "")),
        ([of(None, 3, "reply_ended", agent="namer")], ("owl", 1, "", None, "")),
        ([event("checks_ended", "a", "pipe", call="owl.work", passed=True, problems=[])], ("heron", 2, "", None, "")),
        ([of("solve", 4, "service_started", agent="lynx")], ("lynx", 0, "", None, "")),
        (
            [of("solve#2", 5, "service_started", agent="newt"), tells("solve#2", 5, "1 ended")],
            ("newt", 0, "", None, "newt: 1 ended"),
        ),
        # Both, or it would go back to 1 when the other one says something next.
        ([tells("solve", 4, "3 ended")], ("lynx", 0, "", None, "lynx: 3 ended, newt: 1 ended")),
        ([event("call_stopped", "a", "pipe", call="solve", name="solve")], ("newt", 0, "", None, "1 ended")),
        ([event("step_ended", "a", "pipe")], ("", 0, "", None, "")),
    ]:
        for each in events:
            state.apply(each)
        assert (item.agent, item.attempt, item.text, item.retrying, item.told) == shown


def test_a_service_may_still_work_after_its_command_died_until_a_later_one_got_its_result():
    works = [event("service_started", "a", "pipe", agent="solver")]
    works += [event("service_files", "a", "pipe", folder="services/lab/solver-1", resumes=True)]
    returned, broke_off = (event("service_ended", "a", "pipe", returned=each) for each in (True, False))
    died, stopped = (event("item_stopped", "a", how=how) for how in ("died", "paused"))
    ended = event("item_ended", "a", status="failed", reason="", problems=[])
    state = RunState()
    for events, left, on_their_own in [
        ([*started("a"), *works, broke_off, stopped], 0, 0),  # Its own command has ended it.
        ([*started("a"), *works, died], 1, 1),
        ([*started("a"), *works], 1, 0),
        ([event("item_stopping", "a"), broke_off, stopped], 1, 1),  # It only waited for what the first one left.
        ([*started("a"), *works, broke_off, ended], 1, 1),  # Without `item_stopping`, as at its time limit.
        ([*started("a"), *works, event("item_stopping", "a"), returned, stopped], 0, 0),
    ]:
        for each in events:
            state.apply(each)
        item = state.items["a"]
        assert (len(item.left_services), len(item.on_their_own())) == (left, on_their_own)


async def test_a_real_loop_says_who_works_also_while_a_reply_is_retried(world):
    def write(reply):
        if len(world.replies("writer")) == 1:
            raise TransientError("overloaded")

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[good])

    @check
    def good(ws):
        return []

    world.agent("writer", write)
    state, seen = RunState(), []

    def look(event: Event) -> None:
        state.apply(event)
        item = state.items.get("item")
        if item and item.attempt:
            now = (item.agent, item.checking, item.retry)
            seen.extend([now] if seen[-1:] != [now] else [])

    await world.run_one(pipeline, on_event=look)
    assert seen == [("writer", False, 0), ("writer", False, 1), ("writer", False, 0), ("", True, 0)]


def test_an_item_that_was_cut_off_knows_where_it_was():
    state = fold(
        [
            *started("b", "a"),
            Event("item_started", 10, "a"),
            event("step_started", "a", "pipe"),
            event("step_started", "a", "pipe/draft"),
            event("attempt_started", "a", "pipe/draft", attempt=2, attempts=3, agent="writer"),
            event("item_stopping", "a"),
            event("item_stopping", "b"),
            event("step_ended", "a", "pipe/draft", outcome="failed"),
            event("step_ended", "a", "pipe", outcome="failed"),
            event("item_ended", "b", status="done", reason=None),
            Event("item_stopped", 60, "a", data={"how": "paused"}),
        ]
    )
    assert state.items["a"].cut_off == Place("pipe/draft", "writer", 2, 3), "before its steps ended"
    assert state.items["b"].cut_off is None, "it ended nevertheless"
    assert state.items["a"].seconds(999) == 50

    [again] = queued("a")
    state.apply(again)
    assert state.items["a"].cut_off is None

    died = event("item_stopped", "a", how="died")
    for each in (event("item_started", "a"), event("step_started", "a", "pipe"), died):
        state.apply(each)
    assert state.items["a"].cut_off == Place("pipe"), "that run died, and the one before stopped somewhere else"


INNER = event("step_started", "a", "pipe/one")
LOOP, SECOND = (
    event("attempt_started", "a", "pipe", call=f"{agent}.work", attempt=number, attempts=3, agent=agent)
    for agent, number in (("heron", 2), ("owl", 1))
)
CHECKS, CHECKS_OF_SECOND = (event("checks_started", "a", "pipe", call=f"{agent}.work") for agent in ("heron", "owl"))


@pytest.mark.parametrize(
    ("events", "place"),
    [
        ([LOOP, CHECKS], Place("pipe", "", 2, 3, checking=True)),
        (
            [LOOP, CHECKS, event("reply_started", "a", "pipe", call="heron.work", agent="judge")],
            Place("pipe", "judge", 2, 3),
        ),
        ([LOOP, SECOND, CHECKS_OF_SECOND, CHECKS], Place("pipe", "", 2, 3, checking=True)),
        ([LOOP, INNER], Place("pipe/one")),
        ([INNER, LOOP], Place("pipe", "heron", 2, 3)),
    ],
)
def test_an_item_is_where_a_reply_started_last_or_else_a_loop_checks_or_a_step(events, place):
    state = fold([*started("a"), event("step_started", "a", "pipe"), *events])
    assert state.items["a"].place == place


def test_an_item_that_runs_again_still_says_what_its_last_checks_found_and_that_it_lost_a_machine():
    found = {"name": "is_long", "passed": True, "problems": []}
    checked = event("checks_ended", "a", "pipe", passed=True, problems=[], results=[found])
    item = fold([*started("a"), checked, event("machine_lost", "a", error="gone"), *queued("a")]).items["a"]
    assert item.checks == (found,), "a loop that is reused checks nothing"
    assert item.machines_lost == 1


@pytest.mark.parametrize(
    ("times", "ran"),
    [
        ((1, 4, 5, 9), ((1, 5), (5, 9))),
        ((100, 101, 50, 51), ((100, 100), (50, 51))),  # The clock was set back.
    ],
)
def test_an_item_that_starts_again_after_a_lost_machine_ran_twice(times, ran):
    start, *later = times
    kinds = [
        ("machine_lost", {"error": "gone"}),
        ("item_started", {}),
        ("item_ended", {"status": "done", "reason": None}),
    ]
    then = [replace(event(kind, "a", **data), at=at) for (kind, data), at in zip(kinds, later, strict=True)]
    state = fold([*(replace(each, at=start) for each in started("a")), *then])
    assert state.items["a"].ran(99) == ran
    assert state.items["a"].seconds(99) == state.seconds(99) == sum(end - start for start, end in ran)


@pytest.mark.parametrize("kind", ["save_failed", "machine_lost"])
def test_a_failed_save_is_told_until_there_is_another_one_or_another_machine(kind):
    failed = event(kind, "a", error="refused")
    save = {"save": "s", "settings": "", "use": "some", "options": {}, "until": 1.0, "seconds": 1.0}
    assert fold([*started("a"), failed]).items["a"].unsaved == "refused"
    stopped = event("item_stopped", "a", how="paused")
    assert fold([*started("a"), failed, stopped]).items["a"].unsaved == "refused"
    assert not fold([*started("a"), failed, event("machine_saved", "a", **save)]).items["a"].unsaved
    assert not fold([*started("a"), failed, event("item_started", "a")]).items["a"].unsaved
    assert fold([*started("a"), event(kind, "a", error="")]).items["a"].unsaved, "also without a reason"


def test_a_cost_that_was_not_reported_is_remembered_for_the_item_and_the_run():
    def usage(item: str, cost_usd: float | None) -> Event:
        return event("usage", item, "pipe", input_tokens=100, output_tokens=20, cost_usd=cost_usd)

    state = fold([*started("a", "b"), usage("a", 0.25), usage("b", 0.5), usage("a", None), usage("a", 0.25)])
    for again in ([], started("a", "b")):  # What was spent stays, and so does what is not known about it.
        for each in again:
            state.apply(each)
        assert (state.items["a"].cost_usd, state.items["a"].some_cost_unknown) == (0.5, True)
        assert not state.items["b"].some_cost_unknown
        assert (state.cost_usd, state.some_cost_unknown) == (1.0, True)


def test_the_time_of_a_run_counts_while_any_of_its_items_ran():
    def at(kind: Any, when: float, item: str, **data: Any) -> Event:
        return Event(kind, when, item, data=data)

    state = fold(
        [
            *queued("a", "b", at=5),
            at("item_started", 10, "a"),
            at("item_started", 12, "b"),
            at("item_stopped", 15, "a", how="paused"),
            at("item_ended", 18, "b", status="rejected", reason="too shy"),
            *queued("a", at=100),
            at("item_started", 102, "a"),
        ]
    )
    assert state.seconds(104) == 8 + 2
    assert (state.items["a"].seconds(104), state.items["b"].seconds(104)) == (5 + 2, 6)
    assert state.started_at == 10


def test_the_time_limit_counts_only_while_the_pipeline_works():
    def used_s(*events: tuple[float, str, dict[str, Any]]) -> float:
        began = Event("item_started", 10, "a"), Event("step_started", 10, "a", "pipe")
        after = [Event(kind, at, "a", "pipe", data) for at, kind, data in events]  # ty: ignore[invalid-argument-type]
        return fold([*queued("a"), *began, *after]).items["a"].used_s

    paused, died = {"how": "paused"}, {"how": "died"}
    assert used_s((15, "item_stopping", {}), (60, "item_stopped", paused)) == 5, "without its last save"
    assert used_s((15, "step_ended", {"outcome": "done"}), (60, "item_stopped", died)) == 5, "its files came home"
    assert used_s((15, "machine_lost", {"error": "gone"}), (20, "item_started", {}), (60, "item_stopped", died)) == 50
    assert (
        used_s((15, "item_ended", {"status": "failed", "reason": "late"}), (60, "item_queued", queued("a")[0].data))
        == 0
    )
