"""Details of the run state that the core suite does not reach."""

from typing import Any

import pytest

from minicomb import Agent, MinicombError, Reject, Rubric, check, step, verify
from minicomb.engine.events import Event, Place, RunState, Spent, fold
from minicomb.engine.record import open_record
from minicomb.errors import TransientError
from tests.support.fakes import FakeSandbox


def event(
    kind: Any,
    item: str | None = None,
    step: str | None = None,
    *,
    call: str | None = None,
    turn: int | None = None,
    **data: Any,
) -> Event:
    return Event(kind, 0, item, step, data, call, turn)


def started(*ids: str) -> list[Event]:
    run = event("run_started", pipeline="pipe", items=list(ids), only=[])
    return [run, *(event("item_started", id) for id in ids)]


def test_an_item_knows_when_something_last_happened_in_it():
    state = fold(
        [
            *started("a", "b"),
            Event("tool", 7, "a", "pipe", {"text": "bash: ls"}),
            Event("text", 9, "b", "pipe", {"text": "Yes"}),
        ]
    )
    assert [item.last_at for item in state.items.values()] == [7, 9]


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


def test_an_item_shows_that_its_machine_is_starting_until_it_is_there():
    state = fold([*started("a"), event("machine_starting", "a", save=None)])
    item = state.items["a"]
    assert (item.starting, item.from_save) == (1, False)
    state.apply(event("machine_started", "a", error=None))
    assert item.starting == 0

    state.apply(event("machine_lost", "a"))
    state.apply(event("item_started", "a"))
    state.apply(event("machine_starting", "a", save="s1"))
    assert (item.starting, item.from_save) == (1, True)

    state.apply(event("item_started", "a"))
    assert item.starting == 0, "an earlier run was killed while a machine was starting"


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


def test_an_item_that_was_rejected_keeps_the_problems_it_was_rejected_for():
    draft = [event("step_started", "a", "pipe"), event("step_started", "a", "pipe/draft")]
    found = event("checks_ended", "a", "pipe/draft", passed=False, problems=["the title is missing"])
    ends = [event("step_ended", "a", step, outcome="rejected") for step in ("pipe/draft", "pipe")]
    rejected = event("item_ended", "a", status="rejected", reason="draft left problems")

    assert fold([*started("a"), *draft, found, *ends, rejected]).items["a"].problems == ("the title is missing",)

    photos = [event("step_started", "a", "pipe/photos"), event("step_ended", "a", "pipe/photos", outcome="done")]
    state = fold([*started("a"), *draft, found, ends[0], *photos, ends[1], rejected])
    assert state.items["a"].problems == (), "the pipeline went on, and rejected it for something else"


def test_an_item_shows_who_works_on_it():
    attempt = {"attempt": 1, "attempts": 2, "agent": "writer"}
    state = fold([*started("a"), event("step_started", "a", "pipe")])
    item = state.items["a"]

    seen = []
    for change in [
        event("attempt_started", "a", "pipe", **attempt),
        event("turn_started", "a", "pipe", agent="writer"),
        event("turn_ended", "a", "pipe", agent="writer"),
        event("checks_started", "a", "pipe"),
        event("turn_started", "a", "pipe", turn=2, agent="judge"),
        event("turn_started", "a", "pipe", turn=3, agent="reader"),
        event("turn_ended", "a", "pipe", turn=2, agent="judge"),
        event("turn_ended", "a", "pipe", turn=3, agent="reader"),
        event("checks_ended", "a", "pipe", passed=True, problems=[]),
    ]:
        state.apply(change)
        seen.append((item.agent, item.checking, item.attempt))

    assert seen == [
        ("writer", False, 1),
        ("writer", False, 1),
        ("writer", False, 1),
        ("", True, 1),
        ("judge", False, 1),
        ("reader", False, 1),
        ("reader", False, 1),
        ("", True, 1),
        ("", False, 0),
    ]


def test_what_an_item_shows_belongs_to_one_of_the_turns_that_go_on_in_a_step():
    def of(call: str | None, turn: int, kind: str, **data: Any) -> Event:
        return event(kind, "a", "pipe", call=call, turn=turn, **data)

    def attempt(agent: str, turn: int, number: int) -> list[Event]:
        call = f"{agent}.work"
        started = event("attempt_started", "a", "pipe", call=call, attempt=number, attempts=3, agent=agent)
        return [started, of(call, turn, "turn_started", agent=agent), of(call, turn, "text", text=f"I am {agent}.")]

    def retry(call: str, turn: int) -> Event:
        return of(call, turn, "retry_started", retry=1, retries=3, wait_s=5, error=f"{call} broke off")

    def trials(call: str, turn: int, ended: int) -> Event:
        return of(call, turn, "trials_ended", ended=ended, trials=4)

    state = fold([*started("a"), event("step_started", "a", "pipe")])
    item = state.items["a"]
    for events, shown in [
        ([*attempt("heron", 1, 2), *attempt("owl", 2, 1)], ("owl", 1, "I am owl.", None, 0)),
        ([retry("heron.work", 1)], ("heron", 2, "", "heron.work broke off", 0)),
        ([of(None, 3, "turn_started", agent="namer")], ("heron", 2, "", "heron.work broke off", 0)),
        ([retry("owl.work", 2)], ("owl", 1, "", "owl.work broke off", 0)),
        ([of("owl.work", 2, "retry_ended")], ("heron", 2, "", "heron.work broke off", 0)),
        ([of("heron.work", 1, "retry_ended")], ("namer", 0, "", None, 0)),
        ([of(None, 3, "turn_ended", agent="namer")], ("owl", 1, "", None, 0)),
        ([event("checks_ended", "a", "pipe", call="owl.work", passed=True, problems=[])], ("heron", 2, "", None, 0)),
        ([of("solve", 4, "solve_started", agent="lynx")], ("lynx", 0, "", None, 0)),
        ([of("solve#2", 5, "solve_started", agent="newt"), trials("solve#2", 5, 1)], ("newt", 0, "", None, 1)),
        ([trials("solve", 4, 3)], ("lynx", 0, "", None, 3)),
        ([event("call_stopped", "a", "pipe", call="solve", name="solve")], ("newt", 0, "", None, 1)),
    ]:
        for each in events:
            state.apply(each)
        assert (item.agent, item.attempt, item.text, item.retrying, item.trials_ended) == shown


def test_where_an_item_is_and_what_it_shows_are_the_same_loop():
    def of(whose: str, kind: str, **data: Any) -> Event:
        return event(kind, "a", "pipe", call=f"{whose}.work", turn=len(whose), **data)

    def starts(agent: str, attempt: int) -> list[Event]:
        loop = of(agent, "attempt_started", attempt=attempt, attempts=3, agent=agent)
        return [loop, of(agent, "turn_started", agent=agent), of(agent, "text", text="I see it.")]

    def is_checked(agent: str) -> list[Event]:
        return [of(agent, "turn_ended", agent=agent), of(agent, "checks_started")]

    cut_off = {"retry": 1, "retries": 3, "wait_s": 5, "error": "cut off"}
    both = [*started("a"), event("step_started", "a", "pipe"), *starts("heron", 2), *starts("owl", 1)]
    for events, place in [
        ([], Place("pipe", "owl", 1, 3)),
        ([of("heron", "retry_started", **cut_off)], Place("pipe", "heron", 2, 3)),
        ([*is_checked("owl"), *is_checked("heron")], Place("pipe", "", 2, 3, checking=True)),
        ([*is_checked("heron"), *is_checked("owl")], Place("pipe", "", 1, 3, checking=True)),
        ([*is_checked("heron"), event("retry_started", "a", "pipe", **cut_off)], Place("pipe")),
    ]:
        item = fold([*both, *events]).items["a"]
        assert item.place == Place("pipe", item.agent, item.attempt, item.attempts, item.checking) == place


async def test_a_real_loop_says_who_works_also_while_a_turn_is_retried(world):
    def write(turn):
        if len(world.turns("writer")) == 1:
            raise TransientError("overloaded")
        turn.write("page.md", "A heron.")
        return "Done."

    @check
    def is_long(ws):
        yield "page.md is short"

    @check
    async def good(ws):
        assert not (await verify(ws, [is_long])).passed
        return []

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[good])

    world.agent("writer", write)
    state, seen = RunState(), []

    def look(event: Event) -> None:
        state.apply(event)
        item = state.items["item"]
        assert not item.problems, "what a check finds for itself is not what the loop hears"
        if event.kind != "run_ended" and item.attempt:
            now = (item.agent, item.checking, item.retry)
            seen.extend([now] if seen[-1:] != [now] else [])

    item = await world.run_one(pipeline, on_event=look)
    assert item.status == "done", item.reason
    assert seen == [("writer", False, 0), ("writer", False, 1), ("writer", False, 0), ("", True, 0)]


@pytest.mark.parametrize("breaks", ["check", "turn", "inner loop"])
async def test_nothing_is_left_of_a_loop_that_the_pipeline_saw_end_with_an_error(world, breaks):
    @check
    async def good(ws):
        if breaks == "inner loop":
            await Agent("reader").work(ws, "Read page.md.")
        raise Reject("there is no such bird")

    @step
    async def pipeline(ws):
        try:
            await Agent("writer").work(ws, "Write page.md.", until=[good])
        except MinicombError:
            item = state.items["item"]
            return [item.agent, item.checking, item.attempt]

    def write(turn):
        if breaks == "turn":
            raise MinicombError("the endpoint is down")

    world.agent("writer", write)
    world.agent("reader", lambda turn: "Yes.")
    state = RunState()
    item = await world.run_one(pipeline, on_event=state.apply)
    assert item.value == ["", False, 0], item.reason


def test_an_item_shows_the_trials_that_still_run():
    state = fold([*started("a"), event("step_started", "a", "pipe")])
    item = state.items["a"]

    def trials(ended: int, of: int) -> Event:
        return event("trials_ended", "a", "pipe", ended=ended, trials=of)

    shown = []
    for change in [trials(0, 2), trials(2, 2), trials(0, 0), trials(1, 3), event("step_ended", "a", "pipe")]:
        state.apply(change)
        shown.append((item.trials_ended, item.trials))

    assert shown == [(0, 2), (2, 2), (0, 0), (1, 3), (0, 0)]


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
            event("step_started", "a", "pipe"),
            event("text", "a", "pipe", text="I'll look."),
            event("tool", "a", "pipe", text="Bash: ls\n  images/"),
            event("text", "a", "pipe", text="Found it."),
        ]
    )
    assert state.items["a"].text.splitlines() == ["I'll look.", "→ Bash: ls images/", "Found it."]


def test_an_item_that_was_cut_off_knows_where_it_was():
    state = fold(
        [
            *started("b", "a"),
            Event("item_started", 10, "a"),
            event("step_started", "a", "pipe"),
            event("step_started", "a", "pipe/draft"),
            event("attempt_started", "a", "pipe/draft", attempt=2, attempts=3, agent="writer"),
            event("run_stopping"),
            event("step_ended", "a", "pipe/draft", outcome="failed"),
            event("step_ended", "a", "pipe", outcome="failed"),
            event("item_ended", "b", status="done", reason=None),
            Event("run_ended", 60),
        ]
    )
    assert state.items["a"].cut_off == Place("pipe/draft", "writer", 2, 3), "before its steps ended"
    assert state.items["b"].cut_off is None, "it ended nevertheless"
    assert state.items["a"].seconds(999) == 50

    state.apply(event("run_started", pipeline="pipe", items=["a"], only=[]))
    assert state.items["a"].cut_off is None

    for each in (event("item_started", "a"), event("step_started", "a", "pipe"), event("run_ended")):
        state.apply(each)
    assert state.items["a"].cut_off == Place("pipe"), "that run died, and the one before stopped somewhere else"


def attempt(step: str, agent: str = "writer") -> list[Event]:
    return [
        event("attempt_started", "a", step, attempt=2, attempts=3, agent=agent),
        event("turn_started", "a", step, agent=agent),
    ]


def ends(step: str, outcome: str, agent: str = "writer") -> Event:
    return event("turn_ended", "a", step, agent=agent, outcome=outcome)


CHECKS = [ends("pipe", "done"), event("checks_started", "a", "pipe")]
PASSED = event("checks_ended", "a", "pipe", passed=True, problems=[])
FAILED = event("checks_ended", "a", "pipe", passed=False, problems=["Too short."])


@pytest.mark.parametrize(
    ("events", "place"),
    [
        ([], Place("pipe")),
        (attempt("pipe"), Place("pipe", "writer", 2, 3)),
        ([*attempt("pipe"), *CHECKS], Place("pipe", "", 2, 3, checking=True)),
        ([*attempt("pipe"), *CHECKS, event("turn_started", "a", "pipe", agent="judge")], Place("pipe", "judge", 2, 3)),
        ([*attempt("pipe"), *CHECKS, PASSED], Place("pipe")),
        ([*attempt("pipe"), *CHECKS, FAILED], Place("pipe")),
        ([event("solve_started", "a", "pipe", agent="solver")], Place("pipe", "solver")),
        ([event("solve_started", "a", "pipe", agent="s"), event("solve_ended", "a", "pipe", agent="s")], Place("pipe")),
        ([event("turn_started", "a", "pipe", agent="namer")], Place("pipe", "namer")),
        ([event("turn_started", "a", "pipe", agent="namer"), ends("pipe", "failed", "namer")], Place("pipe")),
        ([event("step_started", "a", "pipe/one"), *attempt("pipe/one")], Place("pipe/one", "writer", 2, 3)),
        (
            [
                *[event("step_started", "a", step) for step in ("pipe/one", "pipe/two")],
                *attempt("pipe/one"),
                event("turn_started", "a", "pipe/two", agent="namer"),
                ends("pipe/two", "done", "namer"),
                event("step_ended", "a", "pipe/two", outcome="done"),
            ],
            Place("pipe/one", "writer", 2, 3),
        ),
    ],
)
def test_an_item_is_where_a_turn_started_last_or_else_a_loop_checks_or_a_step(events, place):
    state = fold([*started("a"), event("step_started", "a", "pipe"), *events])
    assert state.items["a"].place == place


@pytest.mark.parametrize("agent", ["writer", "judge"])
async def test_a_stopped_run_says_where_its_item_was_even_if_stopping_fails(world, monkeypatch, agent):
    async def stop(sandbox):
        raise MinicombError("this sandbox does not stop")

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write about herons.", until=[Rubric(Agent("judge"), {"clear": "It is."})])

    monkeypatch.setattr(FakeSandbox, "stop", stop)
    world.agent("writer", lambda turn: "Done.")
    world.agent("judge", [])
    await world.interrupt(pipeline, {"a": {}}, agent=agent)

    cut_off = open_record(world.out).state().items["a"].cut_off
    assert cut_off == Place("pipeline", agent, 1, world.settings.run.attempts)


def test_items_that_were_cut_off_wait_to_run_again():
    cancelled = fold([*started("a", "b"), event("item_ended", "a", status="done", reason=None), event("run_ended")])
    assert (cancelled.count("done"), cancelled.count("running"), cancelled.count("waiting")) == (1, 0, 1)

    died = fold([*started("a", "b"), event("run_started", pipeline="pipe", items=["a"], only=["a"])])
    assert died.count("running") == 0, "no process works on b any more"


def test_an_item_that_runs_again_still_says_what_its_last_checks_found():
    found = {"name": "is_long", "passed": True, "problems": []}
    checked = event("checks_ended", "a", "pipe", passed=True, problems=[], results=[found])
    again = event("run_started", pipeline="pipe", items=["a"], only=[])
    assert fold([*started("a"), checked, again]).items["a"].checks == (found,), "a loop that is reused checks nothing"


def test_a_cost_that_was_not_reported_is_remembered_for_the_item_and_the_run():
    def usage(item: str, cost_usd: float | None) -> Event:
        return event("usage", item, "pipe", input_tokens=100, output_tokens=20, cost_usd=cost_usd)

    state = fold([*started("a", "b"), usage("a", 0.25), usage("b", 0.5)])
    assert not state.some_cost_unknown

    state.apply(usage("a", None))
    state.apply(usage("a", 0.25))
    assert (state.items["a"].cost_usd, state.items["a"].some_cost_unknown) == (0.5, True)
    assert not state.items["b"].some_cost_unknown
    assert (state.cost_usd, state.some_cost_unknown) == (1.0, True)

    for again in started("a", "b"):
        state.apply(again)
    assert state.items["a"].some_cost_unknown, "what was spent stays, and so does what is not known about it"
    assert not state.items["b"].some_cost_unknown


def test_the_time_adds_up_over_all_runs_also_one_that_died():
    run = {"pipeline": "pipe", "items": ["a"], "only": []}
    state = fold([Event("run_started", 10, data=run), Event("run_ended", 15), Event("run_started", 100, data=run)])
    state.apply(Event("item_started", 102, "a"))
    assert state.items["a"].seconds(104) == 2
    state.apply(Event("run_started", 200, data=run))
    assert state.seconds(204) == 5 + 2 + 4
    assert state.items["a"].seconds(204) == 0, "it had just begun when its run died"

    state.apply(Event("item_started", 201, "a"))
    state.apply(Event("item_ended", 204, "a", data={"status": "rejected", "reason": "too shy"}))
    assert state.items["a"].seconds(999) == 3

    state.apply(Event("run_ended", 206))
    assert state.seconds(999) == 5 + 2 + 6
    state.apply(Event("run_started", 300, data=run))
    state.apply(Event("item_started", 300, "a"))
    assert state.items["a"].seconds(304) == 3 + 4, "like the cost, it counts all runs"


def test_the_last_run_is_told_apart_also_when_the_cost_of_an_earlier_one_is_not_known():
    def usage(cost_usd: float | None) -> Event:
        return event("usage", "a", "pipe", input_tokens=100, output_tokens=20, cost_usd=cost_usd)

    run = {"pipeline": "pipe", "items": ["a"], "only": []}
    state = fold([Event("run_started", 10, data=run), usage(None), Event("run_ended", 15)])
    assert state.last_run(20) is None, "there is only one"

    for each in (Event("run_started", 30, data=run), usage(0.25), Event("run_ended", 32)):
        state.apply(each)
    assert state.last_run(99) == (2, Spent(tokens=120, cost_usd=0.25))
    assert state.some_cost_unknown

    for each in (Event("run_started", 40, data=run), usage(None), Event("run_ended", 43)):
        state.apply(each)
    assert state.last_run(99) == (3, Spent(tokens=120, some_cost_unknown=True))
