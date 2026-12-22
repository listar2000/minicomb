"""The `basic` harness: a small loop with one tool, `bash`, that runs on this machine.

The model's key never enters the sandbox, and the sandbox needs only bash. The model gets long output with its middle
cut out, and a reply that its output limit cut off is continued.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Sequence
from dataclasses import replace

from minicomb.errors import MinicombError
from minicomb.protocols import (
    WORKSPACE,
    Completion,
    CompletionRequest,
    Endpoint,
    HarnessChat,
    Message,
    Sandbox,
    Tool,
    ToolCall,
    Turn,
    TurnEvent,
    Usage,
)
from minicomb.settings import AgentSettings

COMMAND_S = 10 * 60
OUTPUT_LENGTH = 20_000
"""How many characters of a command's standard output, and of its standard error, the model gets."""

SYSTEM = f"""\
You work on the files in {WORKSPACE}, on a Linux machine that you reach only through the `bash` tool. Do what the user \
asks by running commands, and look at the results before you rely on them. Nobody can answer questions while you work, \
so decide for yourself. A reply without a tool call ends your turn, so send one only when you are finished."""

BASH = Tool(
    "bash",
    f"Run a command in a new bash shell in {WORKSPACE}, and get its output and exit code. Files stay for the next "
    "command, but `cd` and variables do not. There is no keyboard, so a command cannot ask for input. It is stopped "
    f"after {COMMAND_S // 60} minutes. Start anything longer with `command > log 2>&1 &` and look at the log later. "
    "Without both redirections, what it prints may be lost, and printing may end it. Very long output comes with its "
    "middle cut out.",
    {
        "type": "object",
        "properties": {"command": {"type": "string", "description": "The command, or a script of several lines."}},
        "required": ["command"],
    },
)

CONTINUE = "Your reply reached its length limit. Continue exactly where it stopped, and repeat nothing."
NOT_TEXT = re.compile("[\0\ud800-\udfff]")
"""What JSON can carry and bash cannot get: a NUL character, and half of a surrogate pair."""
STOPPED = "You were stopped before this command finished, so it may have done a part of its work, or nothing."


class BasicHarness:
    async def open(self, sandbox: Sandbox, agent: AgentSettings, endpoint: Endpoint) -> HarnessChat:
        return _Chat(sandbox, agent, endpoint)


class _Chat:
    def __init__(self, sandbox: Sandbox, agent: AgentSettings, endpoint: Endpoint) -> None:
        self._sandbox = sandbox
        self._agent = agent
        self._endpoint = endpoint
        self._messages = [Message("system", SYSTEM)]
        """What a service would accept at any moment: a tool call never stands here without an answer."""

    async def turn(self, message: str, *, on_event: Callable[[TurnEvent], None]) -> Turn:
        before = len(self._messages)
        self._messages.append(Message("user", message))
        try:
            return await self._work(on_event)
        except Exception:  # Not a cancelled turn, which the chat remembers.
            del self._messages[before:]
            raise

    async def close(self) -> None:
        pass

    async def _work(self, on_event: Callable[[TurnEvent], None]) -> Turn:
        spent: list[Usage] = []
        text = ""
        while True:
            reply = await self._ask(on_event)
            spent.append(reply.usage)
            on_event(TurnEvent("usage", usage=reply.usage))
            text += reply.text
            if reply.tool_calls:
                await self._run(reply, on_event)
                text = ""
            elif not reply.cut:
                return Turn(text, _total(spent))
            elif reply.text.strip():
                self._messages.append(Message("user", CONTINUE))
            else:
                # Asking again would reach the limit again, at the same price.
                raise MinicombError(
                    f"{self._agent.model} reached its output limit without writing anything more; "
                    "raise the limit in the agent's options, or let it think less"
                )

    async def _ask(self, on_event: Callable[[TurnEvent], None]) -> Completion:
        """Get the model's next reply, and add its text to the chat, also when the turn is stopped halfway."""
        pieces: list[str] = []

        def on_text(piece: str) -> None:
            pieces.append(piece)
            on_event(TurnEvent("text", piece))

        request = CompletionRequest(
            self._agent.model, tuple(self._messages), tools=(BASH,), options=self._agent.options
        )
        try:
            reply = await self._endpoint.complete(request, on_text=on_text)
        except asyncio.CancelledError:
            if (written := "".join(pieces)).strip():
                self._messages.append(Message("assistant", written))
            raise
        # Some services refuse a chat with a message that is empty or blank.
        if reply.text.strip() or reply.tool_calls:
            answers = [Message("tool", STOPPED, tool_call_id=call.id) for call in reply.tool_calls]
            said = Message("assistant", reply.text, reply.tool_calls, reasoning=reply.reasoning)
            self._messages += [said, *answers]
        return reply

    async def _run(self, reply: Completion, on_event: Callable[[TurnEvent], None]) -> None:
        """Run the commands of the last reply, and put each result in the place that `_ask` made for it."""
        first = len(self._messages) - len(reply.tool_calls)
        for place, call in enumerate(reply.tool_calls, first):
            match call:
                case ToolCall(name=BASH.name, arguments={"command": str(command)}) if not NOT_TEXT.search(command):
                    on_event(TurnEvent("tool", command))
                    result = await self._result(command)
                case _:
                    result = _mistake(call, cut=reply.cut)
            self._messages[place] = replace(self._messages[place], text=result)

    async def _result(self, command: str) -> str:
        ended = await self._sandbox.exec(command, cwd=WORKSPACE, timeout_s=COMMAND_S)
        parts = [_shorten(ended.stdout)]
        if ended.stderr:
            parts.append(f"Standard error:\n{_shorten(ended.stderr)}")
        parts.append(f"Exit code: {ended.exit_code}" + (" (it ran out of time)" if ended.exit_code == 124 else ""))
        return "\n".join(part for part in parts if part)


def _mistake(call: ToolCall, *, cut: bool) -> str:
    """What the model is told about a call that cannot run."""
    if call.name != BASH.name:
        return f'Nothing was run. There is no tool "{call.name}", only "{BASH.name}".'
    if cut:
        return "Nothing was run. Your reply reached its length limit within this call. Write less in each command."
    return (
        'Nothing was run. The arguments have to be a JSON object such as {"command": "ls -la"}, and the command cannot '
        "hold a NUL character or half of a surrogate pair."
    )


def _shorten(output: str) -> str:
    if len(output) <= OUTPUT_LENGTH:
        return output
    half = OUTPUT_LENGTH // 2
    return f"{output[:half]}\n[{len(output) - 2 * half} characters are cut out here]\n{output[-half:]}"


def _total(spent: Sequence[Usage]) -> Usage:
    """What `spent` adds up to. If one cost is unknown, so is the whole."""
    costs = [usage.cost_usd for usage in spent if usage.cost_usd is not None]
    return Usage(
        sum(usage.input_tokens for usage in spent),
        sum(usage.output_tokens for usage in spent),
        sum(costs) if len(costs) == len(spent) else None,
    )
