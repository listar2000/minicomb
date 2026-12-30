"""A run whose provider answers nobody any more."""

import asyncio
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import pytest

from minicomb import LLM, Agent, MinicombError, Reject, SettingsError, TransientError, step
from minicomb.cli import main
from minicomb.cli.display import display
from minicomb.engine.events import fold
from minicomb.engine.record import Record
from minicomb.harbor import solve
from minicomb.protocols import TurnEvent, Usage
from tests.support.fakes import FakeEndpoint, FakeHarness

ITEMS: dict[str, dict[str, Any]] = {name: {} for name in ("adder", "bee", "crab", "dove", "eel")}
USED_UP = "HTTP 429, come back in 2:00:00: the plan is used up"

type Answer = str | Exception | None
type Asked = list[tuple[str, Mapping[str, Any], bool]]


@pytest.fixture
def outage(monkeypatch) -> Callable[..., Asked]:
    """Say what the provider answers when minicomb asks it for a word, in order, and get what it was asked. An event in
    front of an answer is waited for first."""

    def script(*answers: Answer | tuple[asyncio.Event, Answer]) -> Asked:
        asked: Asked = []
        left = list(answers)

        async def outage(
            self: FakeEndpoint, model: str, options: Mapping[str, Any], *, from_sandbox: bool
        ) -> str | None:
            asked.append((model, options, from_sandbox))
            await asyncio.sleep(0)
            answer = left.pop(0)
            if isinstance(answer, tuple):
                event, answer = answer
                await event.wait()
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(FakeEndpoint, "outage", outage, raising=False)
        return asked

    return script


@step
async def ask_once(ws):
    await LLM("judge").ask("Is it good?")


async def test_no_more_items_start_and_the_same_command_goes_on(world, outage, capsys):
    asked = outage(USED_UP)
    world.limits["at_once"] = 1
    world.llm("judge", ["Yes.", MinicombError(USED_UP), *["Yes."] * 4], options={"effort": "low"})

    first = await world.run(ask_once, ITEMS)

    assert {id: item.status for id, item in first.items()} == {"adder": "done", "bee": "failed"}
    assert asked == [("judge/1", {"effort": "low"}, False)]
    assert world.state.provider_down == {"provider": "fake", "model": "judge/1", "error": USED_UP}
    assert world.state.count("waiting") == 3
    assert main(["show", str(world.out)]) == 0
    told = " ".join(capsys.readouterr().out.split())
    assert f"No more items started, because fake gave no answers from judge/1: {USED_UP} 3 items are left." in told
    assert main(["show", str(world.out), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["provider_down"]["error"] == USED_UP

    second = await world.run(ask_once, ITEMS)

    assert {item.status for item in second.values()} == {"done"}
    assert world.state.provider_down is None


async def test_items_that_run_go_on_as_far_as_they_can(world, outage):
    outage(USED_UP)
    world.limits["at_once"] = 2
    failed = asyncio.Event()
    world.llm("judge", [MinicombError(USED_UP)])
    world.llm("editor", ["Fine."])

    @step
    async def pipeline(ws):
        if await ws.exists("first.md"):
            try:
                await LLM("judge").ask("Is it good?")
            finally:
                failed.set()
        await failed.wait()
        await asyncio.sleep(0.05)
        await LLM("editor").ask("Is it good?")

    items = await world.run(pipeline, {**ITEMS, "adder": {"first.md": "Hiss."}})

    assert {id: item.status for id, item in items.items()} == {"adder": "failed", "bee": "done"}


async def test_a_failure_that_is_about_one_item_does_not_stop_the_others(world, outage):
    asked = outage(None)
    world.limits["at_once"] = 1
    world.llm("judge", [MinicombError("HTTP 400: too long"), *["Yes."] * 4])

    items = await world.run(ask_once, ITEMS)

    assert [item.status for item in items.values()] == ["failed", *["done"] * 4]
    assert len(asked) == 1


async def test_no_item_starts_while_the_provider_is_asked_and_its_retries_can_be_seen(world, outage):
    bee_goes_on, bee_ended = asyncio.Event(), asyncio.Event()
    outage(TransientError("HTTP 503"), TransientError("HTTP 503"), (bee_ended, None))
    world.limits["at_once"] = 2
    world.llm("judge", [MinicombError("HTTP 400"), *["Yes."] * 3])
    world.llm("editor", ["Yes."])

    @step
    async def pipeline(ws):
        if await ws.exists("slow.md"):
            await bee_goes_on.wait()
            await LLM("editor").ask("Is it good?")
        else:
            await LLM("judge").ask("Is it good?")

    seen: list[tuple[str, str | None]] = []

    def on_event(event):
        seen.append((event.kind, event.item))
        if event.kind == "retry_started":
            bee_goes_on.set()
        if (event.kind, event.item) == ("item_ended", "bee"):
            asyncio.get_running_loop().call_later(0.05, bee_ended.set)

    await world.run(pipeline, {**ITEMS, "bee": {"slow.md": ""}}, on_event=on_event)

    assert seen.count(("retry_started", "adder")) == 2
    assert seen.index(("item_started", "crab")) > seen.index(("retry_ended", "adder"))
    assert world.state.count("done") == 4


@pytest.mark.parametrize(
    ("who", "when", "goes_on"),
    [("judge", "meanwhile", True), ("judge", "before", False), ("editor", "meanwhile", False)],
    ids=["the same model", "too early", "another model"],
)
async def test_a_model_that_answers_others_meanwhile_is_not_down(world, outage, who, when, goes_on):
    """It is slow or busy, so the question of a word may have to wait for longer than anyone can."""
    bee_was_answered = asyncio.Event()
    asked = outage((bee_was_answered, TransientError("no answer")))
    world.limits |= {"at_once": 2, "retries": 0}

    def judge(request):
        if "Fail" in request.messages[-1].text:
            raise MinicombError("HTTP 400")
        return "Yes."

    world.llm("judge", judge)
    world.llm("editor", ["Yes."])

    @step
    async def pipeline(ws):
        if await ws.exists("adder.md"):
            if when == "before":
                await bee_was_answered.wait()
            await LLM("judge").ask("Fail.")
        while await ws.exists("bee.md") and when == "meanwhile" and not asked:
            await asyncio.sleep(0)
        await LLM(who if await ws.exists("bee.md") else "judge").ask("Is it good?")
        bee_was_answered.set()
        while when == "before" and not asked:  # When the bee ends, another item may start.
            await asyncio.sleep(0)

    ended = await world.run(pipeline, {**ITEMS, "adder": {"adder.md": ""}, "bee": {"bee.md": ""}})

    assert [item.status for item in ended.values()] == ["failed", *["done"] * (4 if goes_on else 1)]


@pytest.mark.parametrize(
    ("bee", "goes_on"),
    [
        ([TurnEvent("text", "Hm.")], True),
        ([TurnEvent("tool", "ls")], True),
        ([TurnEvent("reply", "Yes.")], True),
        ([TurnEvent("usage", usage=Usage(output_tokens=20)), TurnEvent("failed", USED_UP)], False),
        (0.0, True),
        (None, False),
    ],
    ids=["a text", "a tool", "only a reply", "only what it spent", "a trial with a reward", "a trial without one"],
)
async def test_what_an_agent_or_a_solver_does_can_show_that_its_model_answers(world, outage, monkeypatch, bee, goes_on):
    seen = asyncio.Event()
    asked = outage((seen, TransientError("no answer")))
    world.limits |= {"at_once": 2, "retries": 0}
    world.llm("judge", [MinicombError("HTTP 400"), *["Yes."] * 3])
    world.agent("writer", model="judge/1")
    world.agent("solver", model="judge/1")
    world.trials(lambda trial: bee)

    async def read(self, output):
        for event in bee:
            yield event
        if event.kind in ("text", "tool"):  # The turn goes on.
            seen.set()
            await asyncio.sleep(0.05)
            yield TurnEvent("reply", "Yes.")

    monkeypatch.setattr(FakeHarness, "read", read)

    @step
    async def pipeline(ws):
        if not await ws.exists("bee.md"):
            return await LLM("judge").ask("Is it good?")
        while not asked:
            await asyncio.sleep(0)
        try:
            if isinstance(bee, list):
                await Agent("writer").chat(ws).say("Is it good?")
            else:
                await solve(ws, Agent("solver"), times=1)
        finally:
            seen.set()

    ended = await world.run(pipeline, {**ITEMS, "bee": {"bee.md": ""}})

    assert len(ended) == (5 if goes_on else 2)


async def test_several_items_that_fail_at_once_ask_each_model_once_and_the_next_waits_for_all(world, outage):
    soon, later = asyncio.Event(), asyncio.Event()
    asked = outage((soon, None), (later, USED_UP))
    world.limits["at_once"] = 4
    world.llm("judge", [MinicombError("HTTP 400")] * 2 + ["Yes."])
    world.llm("editor", [MinicombError("HTTP 400")] * 2)
    all_four = asyncio.Barrier(4)

    @step
    async def pipeline(ws):
        try:
            await LLM("editor" if await ws.exists("editor.md") else "judge").ask("Is it good?")
        finally:
            await all_four.wait()
            asyncio.get_running_loop().call_later(0.2, soon.set)
            asyncio.get_running_loop().call_later(0.4, later.set)

    items = {"adder": {}, "bee": {}, "crab": {"editor.md": ""}, "dove": {"editor.md": ""}, "eel": {}}

    assert "eel" not in await world.run(pipeline, items)
    assert sorted(model for model, *_ in asked) == ["editor/1", "judge/1"]


@dataclass
class NoSources(MinicombError):
    """An error that has no hash, because it can be compared."""

    where: str


async def test_the_model_is_found_behind_the_error_of_the_pipeline(world, outage):
    asked = outage(USED_UP)
    world.limits["at_once"] = 1
    world.llm("judge", [MinicombError(USED_UP)])

    @step
    async def pipeline(ws):
        try:
            await LLM("judge").ask("Is it good?")
        except MinicombError as error:
            raise NoSources("the web") from error

    assert list(await world.run(pipeline, ITEMS)) == ["adder"]
    assert len(asked) == 1


@pytest.mark.parametrize("fault", [None, SettingsError("no account"), TypeError("a bug")])
async def test_a_provider_that_cannot_be_asked_fails_only_the_item(world, monkeypatch, fault):
    """One of someone's own, for example."""
    world.limits["at_once"] = 1
    world.agent("writer", [NoSources("the web")] * len(ITEMS))

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.")

    if fault:

        async def outage(*_: Any, **__: Any) -> None:
            raise fault

        monkeypatch.setattr(FakeEndpoint, "outage", outage, raising=False)
    assert {item.status for item in (await world.run(pipeline, ITEMS)).values()} == {"failed"}
    assert len(world.outcomes()) == len(ITEMS)


async def test_a_provider_that_stays_unreachable_ends_the_run(world, outage):
    outage(*[TransientError("nothing answers")] * 3)
    world.limits |= {"at_once": 1, "retries": 2}
    world.llm("judge", [TransientError("nothing answers")] * 3)

    items = await world.run(ask_once, ITEMS)

    assert list(items) == ["adder"]
    assert world.state.provider_down == {"provider": "fake", "model": "judge/1", "error": "nothing answers"}


async def test_the_provider_of_an_agent_and_of_a_solver_is_asked_too(world, outage):
    world.limits["at_once"] = 1
    world.agent("writer", [MinicombError("402: no credit")], options={"effort": "high"})
    world.agent("solver")
    world.trials([None])

    @step
    async def write(ws):
        await Agent("writer").work(ws, "Write page.md.")

    asked = outage(USED_UP)
    assert list(await world.run(write, ITEMS)) == ["adder"]
    assert asked == [("writer/1", {}, True)], "what an agent's options say is for its harness"

    @step
    async def try_it(ws):
        async with asyncio.TaskGroup() as group:
            group.create_task(solve(ws, Agent("solver"), times=1))

    world.out = world.folder / "another"
    asked = outage(USED_UP)
    assert list(await world.run(try_it, ITEMS)) == ["adder"]
    assert asked == [("solver/1", {}, True)]


async def test_nobody_is_asked_when_it_would_change_nothing(world, outage):
    asked = outage()
    world.limits["at_once"] = 1
    world.llm("other", lambda request: "Yes.")

    def refuse(request):
        raise MinicombError(USED_UP)

    world.llm("judge", refuse)

    @step
    async def pipeline(ws, do: str = "ask another"):
        try:
            await LLM("judge").ask("Is it good?")
        except MinicombError as error:
            if do == "reject":
                raise Reject("nobody could judge it") from error
        await LLM("other").ask("Is it good?")

    assert {item.status for item in (await world.run(pipeline, ITEMS)).values()} == {"done"}

    world.out, world.arguments["do"] = world.folder / "rejecting", "reject"
    assert {item.status for item in (await world.run(pipeline, ITEMS)).values()} == {"rejected"}

    world.out, world.arguments = world.folder / "last", {}
    assert (await world.run_one(ask_once)).status == "failed"

    @step
    async def broken(ws):
        raise ValueError("a bug")

    world.out = world.folder / "broken"
    assert {item.status for item in (await world.run(broken, ITEMS)).values()} == {"failed"}
    assert asked == []


async def test_a_log_says_that_no_more_items_start(world, outage, capsys):
    outage(USED_UP)
    world.limits["at_once"] = 1
    world.llm("judge", [MinicombError(USED_UP)])

    with display() as show:
        await world.run(ask_once, ITEMS, on_event=show)

    line = f"No more items start, because fake gives no answers from judge/1: {USED_UP}"
    assert sum(printed.endswith(line) for printed in capsys.readouterr().out.splitlines()) == 1
    assert fold(Record(world.out).events()).provider_down
