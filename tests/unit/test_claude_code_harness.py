"""The `claude-code` harness, with a script that stands for Claude Code in a local folder that stands for a sandbox.

The lines that the script prints have the form of Claude Code 2.1.354's, without the fields that the harness ignores.
"""

import asyncio
import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from minicomb import MinicombError, TransientError
from minicomb.plugins.harnesses.claude_code import ClaudeCodeHarness
from minicomb.protocols import Completion, CompletionRequest, HarnessChat, SandboxSpec, TurnEvent, Usage
from minicomb.settings import AgentSettings
from tests.support.fakes import FakeSandbox

KEY = "sk-fake-123"

PROGRAM = """#!/bin/bash
# Keeps each session in a file, as Claude Code does, and then does what the test says.
if [ "$1" = --version ]; then cat "$HOME/version"; exit; fi
printf '%s\n' "$@" > "$HOME/command-line"
env > "$HOME/environment"
while [ $# -gt 0 ]; do
    case $1 in --session-id) new=$HOME/$2 ;; --resume) old=$HOME/$2 ;; esac
    shift
done
if [ "$old" ]; then cat "$old" > "$new" || exit 1; fi
{ cat; echo; } >> "$new"
ln -sf "$new" "$HOME/last-session"
echo '{"type": "system", "subtype": "init"}'
. "$HOME/reply"
"""


class Program:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        (folder / "workspace").mkdir()
        (folder / "bin").mkdir()
        path = folder / "bin" / "claude"
        path.write_text(PROGRAM)
        path.chmod(0o755)
        self.has_version("2.1.321 (Claude Code)")
        self.sandbox = FakeSandbox(SandboxSpec(env={"PATH": f"{path.parent}:{os.environ['PATH']}"}), folder)

    def has_version(self, version: str) -> None:
        (self.folder / "version").write_text(version + "\n")

    def will(self, script: str) -> None:
        """Say in bash what it does in the next turn."""
        (self.folder / "reply").write_text(script)

    def will_print(self, *messages: dict[str, Any]) -> None:
        self.will(f"cat <<'END'\n{lines(*messages)}END\n")

    def read(self, name: str) -> str:
        return (self.folder / name).read_text()

    def option(self, name: str) -> str:
        """What the last turn's command line gives for an option."""
        arguments = self.read("command-line").splitlines()
        return arguments[arguments.index(name) + 1]

    def remembers(self) -> list[str]:
        """The messages in the session of the last turn."""
        return [json.loads(line)["message"]["content"] for line in self.read("last-session").splitlines() if line]


class Service:
    key: str | None = KEY

    def __init__(self, url: str = "https://birds.example/api/v1") -> None:
        self.url = url

    async def complete(self, request: CompletionRequest, *, on_text: Any = None) -> Completion:
        raise AssertionError("Claude Code calls the model itself")


def lines(*messages: dict[str, Any]) -> str:
    return "".join(json.dumps(message) + "\n" for message in messages)


def event(kind: str, **fields: Any) -> dict[str, Any]:
    return {"type": "stream_event", "event": {"type": kind, **fields}, "parent_tool_use_id": None}


def text(piece: str) -> dict[str, Any]:
    return event("content_block_delta", index=0, delta={"type": "text_delta", "text": piece})


def answer(id: str, *blocks: dict[str, Any], parent: str | None = None, **fields: Any) -> dict[str, Any]:
    """A complete part of an answer. It follows the pieces, if the answer came in pieces."""
    return {"type": "assistant", "message": {"id": id, "content": blocks}, "parent_tool_use_id": parent, **fields}


def tool(name: str, **arguments: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": "toolu_1", "name": name, "input": arguments}


def result(
    text: str = "Done.",
    *,
    usage: tuple[int, int, int, int] = (0, 0, 0, 0),
    in_session: int | None = None,
    **fields: Any,
) -> dict[str, Any]:
    """The last line of a turn. `in_session` is the output tokens of all requests since the session began."""
    names = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
    tokens = dict(zip(names, usage, strict=True))
    models = {"some/model": {"outputTokens": usage[3] if in_session is None else in_session}}
    end = {"type": "result", "subtype": "success", "is_error": False, "result": text}
    return end | {"usage": tokens, "modelUsage": models} | fields


def costly(id: str, cost: float) -> list[dict[str, Any]]:
    """A request that took 20 output tokens."""
    return [event("message_start", message={"id": id}), costing(cost)]


def failure(status: int | None, error: str, text: str = "API Error", **fields: Any) -> list[dict[str, Any]]:
    message = answer("made-up", {"type": "text", "text": text}, error=error)
    return [message, result(text, is_error=True, api_error_status=status, **fields)]


@pytest.fixture
def program(tmp_path: Path) -> Program:
    return Program(tmp_path)


async def open_chat(program: Program, service: Service | None = None) -> HarnessChat:
    agent = AgentSettings("writer", model="some/model", options={"temperature": 0})
    return await ClaudeCodeHarness().open(program.sandbox, agent, service or Service())


def ignore(event: TurnEvent) -> None:
    pass


async def test_a_turn_reports_text_tools_and_usage_as_they_arrive(program):
    output = lines(
        event("message_start", message={"id": "msg_1"}),
        text("Looking"),
        text(" at the birds."),
        answer("msg_1", {"type": "text", "text": "Looking at the birds."}),
        answer("msg_1", tool("Bash", description="List the birds", command="ls birds")),
        event("message_delta", usage={"output_tokens": 20, "cost": 0.25}),
        answer("msg_2", tool("Edit", replace_all=False, file_path="/workspace/heron.md"), parent="toolu_1"),
        answer("msg_2", tool("mcp__birds__count", kinds=["heron"]), parent="toolu_1"),
        answer("msg_3", {"type": "text", "text": "A subagent says this."}, parent="toolu_1"),
        event("message_start", message={"id": "msg_4"}),
        text(f"The key is {KEY}."),
        event("message_delta", usage={"output_tokens": 30, "cost": 0.5}),
        result(f"The key is {KEY}.", usage=(155, 5, 90, 50), in_session=80),
    )
    (program.folder / "output").write_text(output)
    cut = output.index("at the birds")
    program.will(f"""
        head -c {cut} "$HOME/output"
        for _ in {{1..100}}; do [ -e "$HOME/seen" ] && break; sleep 0.05; done
        [ -e "$HOME/seen" ] && tail -c +{cut + 1} "$HOME/output"
    """)
    events: list[TurnEvent] = []

    def on_event(event: TurnEvent) -> None:
        events.append(event)
        (program.folder / "seen").touch()

    turn = await (await open_chat(program)).turn("Look.", on_event=on_event)

    assert events == [
        TurnEvent("text", "Looking"),
        TurnEvent("text", " at the birds."),
        TurnEvent("tool", "Bash: ls birds"),
        TurnEvent("tool", "Edit: /workspace/heron.md"),
        TurnEvent("tool", "mcp__birds__count"),
        TurnEvent("text", "The key is [secret]."),
    ]
    assert turn.text == "The key is [secret]."
    assert turn.usage == Usage(250, 50, None), "nothing says what the subagent's requests cost"


def costing(cost: float) -> dict[str, Any]:
    return event("message_delta", usage={"output_tokens": 20, "cost": cost})


def costing_on_vercel(cost: float) -> dict[str, Any]:
    return event("message_delta", usage={"output_tokens": 20}, provider_metadata={"gateway": {"cost": str(cost)}})


@pytest.mark.parametrize("form", [costing, costing_on_vercel])
async def test_the_cost_is_what_the_endpoint_says_of_all_requests(program, form):
    program.will_print(
        event("message_start", message={"id": "msg_1"}),
        answer("msg_1", tool("Bash", command="ls birds")),
        form(0.25),
        event("message_start", message={"id": "msg_2"}),
        answer("msg_2", {"type": "text", "text": "Two herons."}),
        form(0.5),
        result(usage=(200, 0, 0, 40)),
    )

    turn = await (await open_chat(program)).turn("Look.", on_event=ignore)

    assert turn.usage == Usage(200, 40, 0.75)


@pytest.mark.parametrize(
    "request_without_cost",
    [
        [event("message_start", message={"id": "msg_2"}), event("message_delta", usage={"output_tokens": 20})],
        [event("message_start", message={"id": "msg_2"}), text("The her")],
        [answer("msg_2", {"type": "text", "text": "An answer that did not come as a stream."})],
    ],
    ids=["no cost", "broken off", "whole"],
)
async def test_the_cost_is_unknown_when_one_request_does_not_say_it(program, request_without_cost):
    program.will_print(event("message_start", message={"id": "msg_1"}), costing(0.25), *request_without_cost, result())

    turn = await (await open_chat(program)).turn("Look.", on_event=ignore)

    assert turn.usage.cost_usd is None


async def test_the_cost_is_unknown_when_a_request_is_not_shown(program):
    program.will_print(*costly("msg_1", 0.25), result(usage=(100, 0, 0, 20), in_session=50))

    turn = await (await open_chat(program)).turn("Search for herons.", on_event=ignore)

    assert turn.usage == Usage(100, 20, None)


async def test_earlier_turns_do_not_make_the_cost_unknown(program):
    chat = await open_chat(program)
    program.will_print(*costly("msg_1", 0.25), result(usage=(100, 0, 0, 20), in_session=20))
    assert (await chat.turn("One.", on_event=ignore)).usage.cost_usd == 0.25

    # A turn that failed is not in the session that the next one continues.
    program.will_print(*failure(529, "server_error", in_session=30))
    with pytest.raises(TransientError):
        await chat.turn("Two.", on_event=ignore)
    program.will_print(*costly("msg_2", 0.5), result(usage=(100, 0, 0, 20), in_session=40))
    assert (await chat.turn("Two.", on_event=ignore)).usage.cost_usd == 0.5

    # One that was stopped is.
    stopped = lines(result(usage=(100, 0, 0, 5), in_session=45))
    program.will("""
        trap 'kill $!; cat "$HOME/stopped"; exit' INT
        sleep 20 &
        touch "$HOME/started"
        wait
    """)
    (program.folder / "stopped").write_text(stopped)
    turn = asyncio.create_task(chat.turn("Three.", on_event=ignore))
    while not (program.folder / "started").exists():
        await asyncio.sleep(0.01)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    program.will_print(*costly("msg_3", 1.0), result(usage=(100, 0, 0, 20), in_session=65))
    assert (await chat.turn("Four.", on_event=ignore)).usage.cost_usd == 1.0


async def test_an_answer_that_comes_whole_after_its_stream_broke_off_is_reported(program):
    program.will_print(
        event("message_start", message={"id": "msg_1"}),
        text("The her"),
        answer("msg_2", {"type": "text", "text": "The heron waits."}),
        result("The heron waits.", usage=(200, 0, 0, 21)),
    )
    events: list[TurnEvent] = []

    turn = await (await open_chat(program)).turn("Look.", on_event=events.append)

    assert events == [TurnEvent("text", "The her"), TurnEvent("text", "The heron waits.")]
    assert turn.usage == Usage(200, 21, None), "the endpoint reported no cost"


@pytest.mark.parametrize(
    ("status", "error", "expected"),
    [
        (429, "rate_limit", TransientError),
        (529, "server_error", TransientError),
        (None, "server_error", TransientError),  # a lost connection
        (401, "authentication_failed", MinicombError),
        (402, "unknown", MinicombError),
        (404, "model_not_found", MinicombError),
        (None, "invalid_request", MinicombError),  # a refusal
    ],
)
async def test_only_a_failure_that_may_pass_is_transient(program, status, error, expected):
    program.will_print(*failure(status, error, f"API Error: no answer for {KEY}"))

    with pytest.raises(MinicombError, match=r"no answer for \[secret\]") as raised:
        await (await open_chat(program)).turn("Look.", on_event=ignore)
    assert type(raised.value) is expected


@pytest.mark.parametrize(
    ("script", "expected"),
    [("exit 137", TransientError), ("echo \"unknown option '--model'\" >&2; exit 1", MinicombError)],
)
async def test_a_program_that_ends_without_a_result_is_an_error(program, script, expected):
    program.will(script)

    with pytest.raises(MinicombError, match="Claude Code broke off") as raised:
        await (await open_chat(program)).turn("Look.", on_event=ignore)
    assert type(raised.value) is expected


async def test_a_failed_turn_is_forgotten(program):
    chat = await open_chat(program)
    program.will_print(result())
    await chat.turn("Remember the heron.", on_event=ignore)
    program.will_print(*failure(529, "server_error"))
    with pytest.raises(TransientError):
        await chat.turn("List the birds.", on_event=ignore)

    program.will_print(result())
    await chat.turn("List the birds.", on_event=ignore)

    assert program.remembers() == ["Remember the heron.", "List the birds."]


async def test_a_stopped_turn_is_interrupted_and_remembered(program):
    chat = await open_chat(program)
    program.will("""
        trap 'kill $!; touch "$HOME/interrupted"; exit' INT
        sleep 20 &
        touch "$HOME/started"
        wait
    """)
    turn = asyncio.create_task(chat.turn("List the birds.", on_event=ignore))
    while not (program.folder / "started").exists():
        await asyncio.sleep(0.01)

    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    assert (program.folder / "interrupted").exists(), "a program that is killed cannot end its command"

    program.will_print(result())
    await chat.turn("Only the waders.", on_event=ignore)
    assert program.remembers() == ["List the birds.", "Only the waders."]


async def test_a_turn_that_is_stopped_before_it_starts_leaves_the_chat_usable(program):
    chat = await open_chat(program)
    program.will_print(result())
    await chat.turn("Remember the heron.", on_event=ignore)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0):
            await chat.turn("List the birds.", on_event=ignore)

    await chat.turn("Only the waders.", on_event=ignore)

    assert program.remembers() == ["Remember the heron.", "Only the waders."]


async def test_a_message_that_looks_like_a_command_reaches_the_model_as_text(program):
    chat = await open_chat(program)
    program.will_print(result())

    await chat.turn("/clear", on_event=ignore)

    sent = json.loads(program.read("last-session"))
    assert sent["message"] == {"role": "user", "content": "/clear"}
    assert sent["client_composed"] is True, "without this, Claude Code runs the command"
    assert program.option("--input-format") == "stream-json"


async def test_no_file_in_the_sandbox_configures_the_program(program):
    program.will_print(result())

    await (await open_chat(program)).turn("Look.", on_event=ignore)

    assert program.option("--setting-sources") == "", "neither the workspace's nor what an earlier agent left at home"


async def test_the_program_keeps_no_notes_that_another_chat_would_read(program):
    program.will_print(result())

    await (await open_chat(program)).turn("Look.", on_event=ignore)

    assert "CLAUDE_CODE_DISABLE_AUTO_MEMORY=1" in program.read("environment").splitlines()


async def test_an_error_never_shows_a_part_of_the_key(program):
    after = "y" * 995
    program.will(f"echo '{KEY}{after}' >&2; exit 1")

    with pytest.raises(MinicombError, match="yyy") as raised:
        await (await open_chat(program)).turn("Look.", on_event=ignore)

    assert "123" not in str(raised.value), "the key was cut before it was hidden"


@pytest.mark.parametrize(
    "url", ["https://birds.example/api/v1", "https://birds.example/api/v1/", "https://birds.example/api"]
)
async def test_the_program_finds_the_endpoint_and_the_options_in_its_environment(program, url):
    program.will_print(result())

    await (await open_chat(program, Service(url))).turn("Look.", on_event=ignore)

    environment = dict(line.split("=", 1) for line in program.read("environment").splitlines())
    assert environment["ANTHROPIC_BASE_URL"] == "https://birds.example/api", "Claude Code adds /v1"
    assert environment["ANTHROPIC_AUTH_TOKEN"] == KEY
    assert json.loads(environment["CLAUDE_CODE_EXTRA_BODY"]) == {"temperature": 0}
    assert environment["CLAUDE_CODE_MAX_RETRIES"] == "3", "its own default is 10"
    assert KEY not in program.read("command-line")


@pytest.mark.parametrize("version", ["2.1.320 (Claude Code)", "2.1.99 (Claude Code)", "1.9.400 (Claude Code)", ""])
async def test_a_program_that_is_too_old_is_refused(program, version):
    program.has_version(version)

    with pytest.raises(MinicombError, match=r"2\.1\.321 or newer") as raised:
        await open_chat(program)
    assert not isinstance(raised.value, TransientError)


@pytest.mark.parametrize("version", ["2.1.321 (Claude Code)", "2.1.1000 (Claude Code)", "2.10.0", "3.0.0-beta.1"])
async def test_a_program_that_is_new_enough_is_used(program, version):
    program.has_version(version)

    await open_chat(program)


async def test_an_install_that_fails_is_transient(tmp_path):
    bash = shutil.which("bash")
    assert bash
    (tmp_path / "bash").symlink_to(bash)
    sandbox = FakeSandbox(SandboxSpec(env={"PATH": str(tmp_path)}), tmp_path)

    with pytest.raises(TransientError, match="could not be installed"):
        await ClaudeCodeHarness().open(sandbox, AgentSettings("writer", model="some/model"), Service())
