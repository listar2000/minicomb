"""What the `basic` harness does when a command or a reply does not end well."""

import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest

from minicomb import MinicombError
from minicomb.plugins.harnesses import basic
from minicomb.protocols import Completion, CompletionRequest, HarnessChat, SandboxSpec, ToolCall, TurnEvent, Usage
from minicomb.settings import AgentSettings
from tests.support.fakes import FakeSandbox


class Model:
    """An endpoint that gives its replies in order. When it has none, it writes a little and then hangs."""

    url = "http://fake.invalid/v1"
    key: str | None = None

    def __init__(self, *replies: Completion) -> None:
        self.replies = list(replies)
        self.requests: list[CompletionRequest] = []

    async def complete(self, request: CompletionRequest, *, on_text: Callable[[str], None] | None = None) -> Completion:
        self.requests.append(request)
        if not self.replies:
            assert on_text
            on_text("I was going to")
            await asyncio.Event().wait()
        return self.replies.pop(0)


async def open_chat(folder: Path, model: Model) -> HarnessChat:
    (folder / "workspace").mkdir()
    return await basic.BasicHarness().open(FakeSandbox(SandboxSpec(), folder), AgentSettings(model="some/model"), model)


def ignore(event: TurnEvent) -> None:
    pass


async def test_a_command_that_takes_too_long_is_stopped_and_the_model_gets_what_it_printed(tmp_path, monkeypatch):
    # Time stands still until the command has printed something, however slowly it starts.
    loop = asyncio.get_running_loop()
    now = loop.time()
    monkeypatch.setattr(loop, "time", lambda: now)
    slow = ToolCall("call-1", "bash", {"command": "echo started; touch printed; sleep 20"})
    model = Model(Completion("", (slow,)), Completion("Done."))
    chat = await open_chat(tmp_path, model)

    turn = asyncio.create_task(chat.turn("Go.", on_event=ignore))
    while not (tmp_path / "workspace" / "printed").exists():
        await asyncio.sleep(0)
    while not turn.done():
        now += basic.COMMAND_S
        await asyncio.sleep(0)
    await turn

    answer = model.requests[1].messages[-1].text
    assert "started" in answer
    assert "out of time" in answer


@pytest.mark.parametrize(
    ("arguments", "cut", "reason"),
    [
        ({"command": "echo one\0two"}, False, "NUL"),
        ({"command": "echo \ud800"}, False, "surrogate"),
        ({}, True, "length limit"),  # The limit came before the first argument.
    ],
)
async def test_a_call_that_cannot_run_is_answered_with_the_reason(tmp_path, arguments, cut, reason):
    call = ToolCall("call-1", "bash", arguments)
    model = Model(Completion("", (call,), cut=cut), Completion("Done."))
    chat = await open_chat(tmp_path, model)

    await chat.turn("Go.", on_event=ignore)

    assert reason in model.requests[1].messages[-1].text


async def test_a_model_gets_its_reasoning_back_with_the_result_of_a_command(tmp_path):
    call = ToolCall("call-1", "bash", {"command": "ls"})
    model = Model(Completion("", (call,), reasoning={"thought": "First I look around."}), Completion("Done."))
    chat = await open_chat(tmp_path, model)

    await chat.turn("Go.", on_event=ignore)

    [reply, result] = model.requests[1].messages[-2:]
    assert reply.reasoning == {"thought": "First I look around."}
    assert result.role == "tool"


async def test_a_reply_that_was_cut_off_is_continued_and_becomes_one_text(tmp_path):
    model = Model(Completion('{"points": ', cut=True), Completion("4}"))
    chat = await open_chat(tmp_path, model)

    turn = await chat.turn("Score it.", on_event=ignore)

    assert turn.text == '{"points": 4}'
    asked = model.requests[1].messages
    assert [message.role for message in asked] == ["system", "user", "assistant", "user"]


async def test_a_turn_has_no_cost_when_one_of_its_completions_does_not_say_its_own(tmp_path):
    priced, unpriced = Usage(100, 20, 0.10), Usage(50, 10, None)
    chat = await open_chat(tmp_path, Model(Completion("Half", usage=priced, cut=True), Completion(".", usage=unpriced)))

    turn = await chat.turn("Go.", on_event=ignore)

    assert turn.usage == Usage(150, 30, None), "$0.10 would look like the whole cost"


async def test_a_blank_reply_is_not_sent_back_because_some_services_refuse_one(tmp_path):
    model = Model(Completion("\n"), Completion("Done."))
    chat = await open_chat(tmp_path, model)

    await chat.turn("Go.", on_event=ignore)
    await chat.turn("Go on.", on_event=ignore)

    assert [message.text for message in model.requests[1].messages[1:]] == ["Go.", "Go on."]


async def test_a_reply_that_reached_its_limit_with_nothing_written_is_not_asked_for_again(tmp_path):
    chat = await open_chat(tmp_path, Model(Completion("", cut=True)))

    with pytest.raises(MinicombError, match="output limit"):
        await chat.turn("Think hard.", on_event=ignore)


async def test_a_turn_that_is_stopped_while_the_model_writes_keeps_what_it_wrote(tmp_path):
    model = Model()
    chat = await open_chat(tmp_path, model)

    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await chat.turn("Write a poem.", on_event=ignore)
    model.replies.append(Completion("Done."))
    await chat.turn("Shorter.", on_event=ignore)

    texts = [message.text for message in model.requests[1].messages]
    assert texts[1:] == ["Write a poem.", "I was going to", "Shorter."]
