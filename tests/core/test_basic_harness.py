"""The `basic` harness: a model with bash, in a local folder that stands for a sandbox."""

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from minicomb import TransientError
from minicomb.plugins.harnesses.basic import BasicHarness
from minicomb.protocols import (
    Completion,
    CompletionRequest,
    HarnessChat,
    Message,
    SandboxSpec,
    ToolCall,
    TurnEvent,
    Usage,
)
from minicomb.settings import AgentSettings
from tests.support.fakes import FakeSandbox


@dataclass
class Reply:
    """What the model answers: text, commands for bash, and any other tool calls."""

    text: str = ""
    commands: Sequence[str] = ()
    calls: Sequence[ToolCall] = ()
    usage: Usage = field(default_factory=Usage)
    cut: bool = False


class Model:
    """An endpoint that gives its replies in order, and raises those that are errors."""

    url = "http://fake.invalid/v1"
    key: str | None = "sk-fake"

    def __init__(self, *replies: Reply | Exception) -> None:
        self.replies = list(replies)
        self.requests: list[CompletionRequest] = []

    async def complete(self, request: CompletionRequest, *, on_text: Callable[[str], None] | None = None) -> Completion:
        self.requests.append(request)
        calls = {call.id for message in request.messages for call in message.tool_calls}
        answered = {message.tool_call_id for message in request.messages if message.role == "tool"}
        assert calls == answered, "a real service refuses a chat with an unanswered tool call"

        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        for piece in (reply.text[:5], reply.text[5:]):
            if piece and on_text:
                on_text(piece)
        # The specification names the tool but not its argument, so read that from the tool, as a model does.
        [bash] = request.tools
        argument = next(iter(bash.parameters.get("required") or bash.parameters["properties"]))
        number = len(self.requests)
        commands = [
            ToolCall(f"call-{number}-{n}", bash.name, {argument: command}) for n, command in enumerate(reply.commands)
        ]
        return Completion(reply.text, (*commands, *reply.calls), reply.usage, reply.cut)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    folder = tmp_path / "sandbox" / "workspace"
    folder.mkdir(parents=True)
    return folder


async def open_chat(workspace: Path, model: Model) -> HarnessChat:
    agent = AgentSettings("writer", model="some/model", options={"temperature": 0})
    return await BasicHarness().open(FakeSandbox(SandboxSpec(), workspace.parent), agent, model)


def ignore(event: TurnEvent) -> None:
    pass


def results(request: CompletionRequest) -> list[Message]:
    return [message for message in request.messages if message.role == "tool"]


async def test_commands_run_in_the_workspace_until_the_model_stops_calling_tools(workspace):
    model = Model(
        Reply("Writing.", ["echo hello > note.txt"]),
        Reply("Next I will", cut=True),
        Reply(commands=["cat note.txt > copy.txt"]),
        Reply("Done."),
    )
    chat = await open_chat(workspace, model)

    turn = await chat.turn("Write note.txt and copy it.", on_event=ignore)

    assert turn.text == "Done."
    assert (workspace / "copy.txt").read_text() == "hello\n"
    assert len(model.requests) == 4, "a reply that was cut off is not the end"
    assert "Write note.txt and copy it." in [message.text for message in model.requests[0].messages]
    assert all(request.model == "some/model" for request in model.requests)
    assert all(request.options == {"temperature": 0} for request in model.requests)


async def test_the_model_gets_the_output_and_exit_code_of_its_commands(workspace):
    model = Model(Reply(commands=["echo found; echo broken >&2; exit 37", "echo second"]), Reply("Done."))
    chat = await open_chat(workspace, model)

    await chat.turn("Look.", on_event=ignore)

    first, second = results(model.requests[1])
    for part in ("found", "broken", "37"):
        assert part in first.text
    assert "second" in second.text


async def test_a_chat_remembers_its_earlier_turns(workspace):
    model = Model(Reply(commands=["echo heron"]), Reply("The word is heron."), Reply("You're welcome."))
    chat = await open_chat(workspace, model)

    await chat.turn("Find the word.", on_event=ignore)
    await chat.turn("Thank you.", on_event=ignore)

    remembered = [message for message in model.requests[-1].messages if message.role != "system"]
    assert [message.role for message in remembered] == ["user", "assistant", "tool", "assistant", "user"]
    assert "heron" in remembered[2].text
    assert [remembered[n].text for n in (0, 3, 4)] == ["Find the word.", "The word is heron.", "Thank you."]


async def test_a_chat_is_still_usable_after_a_transient_error(workspace):
    model = Model(
        Reply(commands=["echo one >> log.txt"]),
        TransientError("endpoint overloaded"),
        Reply(commands=["echo two >> log.txt"]),
        Reply("Done."),
    )
    chat = await open_chat(workspace, model)

    with pytest.raises(TransientError, match="endpoint overloaded"):
        await chat.turn("Write the log.", on_event=ignore)
    assert len(model.requests) == 2, "a harness does not retry, because the display could not show it"

    turn = await chat.turn("Write the log.", on_event=ignore)
    assert turn.text == "Done."
    assert "two" in (workspace / "log.txt").read_text()
    asked = [message.text for message in model.requests[2].messages]
    assert asked.count("Write the log.") == 1, "the chat forgot the turn that failed"


async def test_a_turn_that_is_stopped_ends_its_command_and_is_remembered(workspace):
    model = Model(Reply("Writing.", ["echo half > note.txt; sleep 0.7; echo late > late.txt"]), Reply("Finished."))
    chat = await open_chat(workspace, model)

    writing = asyncio.create_task(chat.turn("Write note.txt.", on_event=ignore))
    while not (workspace / "note.txt").exists() and not writing.done():
        await asyncio.sleep(0.01)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0):
            await writing
    turn = await chat.turn("note.txt is too short.", on_event=ignore)

    assert turn.text == "Finished."
    texts = [message.text for message in model.requests[1].messages]
    assert "Write note.txt." in texts and "Writing." in texts, "the model has to know what it was doing"
    await asyncio.sleep(0.9)
    assert [path.name for path in workspace.iterdir()] == ["note.txt"]


async def test_text_and_commands_are_reported_as_they_happen(workspace):
    chat = await open_chat(workspace, Model(Reply("Looking at the files.", ["ls -la"]), Reply("Done.")))
    events: list[TurnEvent] = []

    await chat.turn("Look.", on_event=events.append)

    [tool] = [n for n, event in enumerate(events) if event.kind == "tool"]
    assert "".join(event.text for event in events[:tool]) == "Looking at the files."
    assert "ls -la" in events[tool].text
    assert "".join(event.text for event in events[tool + 1 :]) == "Done."


async def test_a_turn_reports_what_all_its_requests_spent(workspace):
    model = Model(
        Reply(commands=["true"], usage=Usage(100, 20, 0.25)),
        Reply("Done.", usage=Usage(150, 30, 0.5)),
        Reply("Again.", usage=Usage(10, 5, None)),
    )
    chat = await open_chat(workspace, model)

    first = await chat.turn("Go.", on_event=ignore)
    second = await chat.turn("Again.", on_event=ignore)

    assert first.usage == Usage(250, 50, 0.75)
    assert second.usage == Usage(10, 5, None), "only this turn, and no cost when the endpoint gives none"


async def test_very_long_output_is_cut_and_keeps_its_end(workspace):
    model = Model(
        Reply(commands=["seq 1 200000; echo the last line", "head -c 1000000 /dev/zero | tr '\\0' x"]), Reply("Done.")
    )
    chat = await open_chat(workspace, model)

    await chat.turn("Count.", on_event=ignore)

    lines, one_line = results(model.requests[1])
    assert len(lines.text) < 100_000
    assert "the last line" in lines.text, "an error is usually at the end"
    assert len(one_line.text) < 100_000


async def test_a_malformed_tool_call_is_answered_and_the_turn_goes_on(workspace):
    model = Model(
        Reply(
            commands=["echo fine > note.txt"],
            calls=[
                ToolCall("no-arguments", "bash", {}),
                ToolCall("wrong-argument", "bash", {"nonsense": 1}),
                ToolCall("unknown-tool", "python", {"code": "1 + 1"}),
                ToolCall("not-json", "bash", '{"command": "ec'),
            ],
        ),
        Reply("Done."),
    )
    chat = await open_chat(workspace, model)

    turn = await chat.turn("Write note.txt.", on_event=ignore)

    assert turn.text == "Done."
    assert (workspace / "note.txt").read_text() == "fine\n"
    answers = {message.tool_call_id: message.text for message in results(model.requests[1])}
    wrong = ("no-arguments", "wrong-argument", "unknown-tool", "not-json")
    assert all(answers[id] for id in wrong), "each says what was wrong"
