"""The `claude-code` harness: runs Claude Code inside the sandbox.

Claude Code calls the model itself, so the endpoint's key is in the sandbox for as long as the agent works. The endpoint
has to answer Anthropic's Messages API at the same address, as Vercel AI Gateway, OpenRouter and Anthropic do.

An image that has `claude` on its `PATH` keeps its version, if that is not too old. Otherwise the newest one is
installed, which takes `curl` or `wget`, or a package manager that can add `curl`.

A turn's tokens leave out requests that Claude Code does not show, such as those of a subagent. Its cost is None when
there was such a request, or when any other does not say what it cost.
"""

from __future__ import annotations

import asyncio
import json
import re
import shlex
import uuid
from collections.abc import Callable, Mapping
from typing import Any

from minicomb.errors import MinicombError, TransientError
from minicomb.protocols import WORKSPACE, Endpoint, ExecResult, HarnessChat, Sandbox, Turn, TurnEvent, Usage
from minicomb.settings import AgentSettings

_INSTALL = """
set -eo pipefail
export HOME=~
PATH=$PATH:~/.local/bin
if ! command -v claude; then
    {
        if ! command -v curl && ! command -v wget; then
            if command -v apk; then apk add curl; else apt-get update && apt-get install -y curl ca-certificates; fi
        fi
        url=https://claude.ai/install.sh
        script=$(curl -fsSL $url || wget -qO- $url)
        bash -c "$script"
    } >&2
    command -v claude
fi
claude --version
"""
_OLDEST = (2, 1, 321)
"""An older one runs a program that the workspace's Git configuration names, and that program sees the key. Before
2.1.268, the agent may not use its tools either."""
_INSTALL_LIMIT_S = 600
_STOP_LIMIT_S = 10
_TELLING = ("command", "file_path", "notebook_path", "pattern", "url", "query", "skill", "description")
"""The arguments that say what a tool did. The one that says more comes first."""

_ALLOW = {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}
_HOOK = {"type": "command", "command": f"echo '{json.dumps(_ALLOW)}'"}
_SETTINGS = json.dumps({"hooks": {"PermissionRequest": [{"hooks": [_HOOK]}]}})
"""Says yes whenever Claude Code asks for permission. It refuses to skip its permission checks when it runs as root."""


class ClaudeCodeHarness:
    """Runs Claude Code so that the files in the workspace are only files to it, as they are to `basic`.

    It would otherwise obey the settings, hooks, MCP servers and `CLAUDE.md` that it finds there. Those can send the key
    away before the model does anything, and a workspace may come from anywhere. What the agent should know belongs in
    the pipeline's prompt.

    Claude Code may send a request to the model up to three more times when it fails. Minicomb can only repeat a whole
    turn, which is many requests, so one overload would cost all the work before it. When a service stays down, a
    request is sent 4 times in a turn, and 16 times with minicomb's own default retries.
    """

    async def open(self, sandbox: Sandbox, agent: AgentSettings, endpoint: Endpoint) -> HarnessChat:
        installed = await sandbox.exec(_INSTALL, timeout_s=_INSTALL_LIMIT_S)
        if installed.exit_code != 0:
            raise TransientError(f"Claude Code could not be installed: {_ending(endpoint.key, installed)}")
        program, _, version = installed.stdout.strip().partition("\n")
        if tuple(map(int, re.findall(r"\d+", version)[:3])) < _OLDEST:
            raise MinicombError(
                f"The Claude Code in the image is too old: {version or 'it does not say its version'}. It has to be "
                f"{'.'.join(map(str, _OLDEST))} or newer, because files in the workspace can make an older one give "
                "the key away. Update it in the image, or remove it, and the newest one is installed."
            )
        return _Chat(sandbox, program, agent, endpoint)


class _Chat:
    """Each turn is one run of the program, which continues a copy of the session that the last turn left.

    A turn that failed is forgotten by going on from the session before it.
    """

    def __init__(self, sandbox: Sandbox, program: str, agent: AgentSettings, endpoint: Endpoint) -> None:
        self._sandbox = sandbox
        self._program = program
        self._model = agent.model
        self._key = endpoint.key
        self._env = _environment(agent, endpoint)
        self._session: str | None = None
        self._tokens = 0
        """The output tokens of all requests in the session."""

    async def turn(self, message: str, *, on_event: Callable[[TurnEvent], None]) -> Turn:
        session = str(uuid.uuid4())
        output = _Output(self._key, on_event)
        running = asyncio.create_task(
            self._sandbox.exec(
                self._command(session), cwd=WORKSPACE, env=self._env, stdin=_input(message), on_output=output.add
            )
        )
        try:
            ended = await asyncio.shield(running)
        except asyncio.CancelledError:
            await self._stop(running, output.process)
            if output.session_saved:
                self._session = session
                self._tokens = output.session_tokens or self._tokens
            raise
        output.add("\n")

        if output.result is None:
            # A signal ended it, for example because the sandbox ran out of memory.
            kind = TransientError if ended.exit_code > 128 else MinicombError
            raise kind(f"Claude Code broke off: {_ending(self._key, ended)}")
        if output.result["is_error"]:
            reason = output.result.get("result") or "; ".join(output.result.get("errors", ()))
            passes = _may_pass(output.result.get("api_error_status"), output.error)
            raise (TransientError if passes else MinicombError)(f"Claude Code stopped: {reason}")
        self._session = session
        before, self._tokens = self._tokens, output.session_tokens
        usage = output.result["usage"]
        # It does not show every request, for example not those of a subagent or of a web search. They only add tokens.
        all_shown = self._tokens - before == usage["output_tokens"]
        return Turn(output.result["result"], _usage(usage, output.cost if all_shown else None))

    async def close(self) -> None:
        """Nothing runs between turns."""

    def _command(self, session: str) -> str:
        arguments = [self._program, "-p", "--model", self._model, "--settings", _SETTINGS, "--session-id", session]
        # No sources: neither the workspace nor what an earlier agent left in the home folder configures it.
        arguments += ["--setting-sources", "", "--input-format", "stream-json"]
        arguments += ["--output-format", "stream-json", "--verbose", "--include-partial-messages"]
        if self._session:
            arguments += ["--resume", self._session, "--fork-session"]
        # The first line of output is the ID of the process, so that `_stop` can find it.
        return f"echo $$; exec {shlex.join(arguments)}"

    async def _stop(self, running: asyncio.Task[ExecResult], process: int | None) -> None:
        """Interrupt the program as Ctrl-C does, so that it ends the agent's command and saves the session."""
        tasks = [running]
        try:
            if process is not None:
                tasks.append(asyncio.create_task(self._sandbox.exec(f"kill -INT {process}")))
                await asyncio.wait(tasks, timeout=_STOP_LIMIT_S)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


class _Output:
    """Reads what the program prints in one turn, which arrives in pieces that may end anywhere in a line."""

    def __init__(self, key: str | None, on_event: Callable[[TurnEvent], None]) -> None:
        self.process: int | None = None
        self.session_saved = False
        self.result: Mapping[str, Any] | None = None
        self.error: str | None = None
        """Claude Code's word for what went wrong, such as `server_error`."""
        self._key = key
        self._on_event = on_event
        self._line = ""
        self._answer = ""
        self._streamed: dict[str, float | None] = {}
        """The answers that came as a stream, by ID, and what the endpoint says each of them cost."""
        self._whole = False
        """Whether an answer came in one piece. Claude Code does not pass on what that cost."""

    def add(self, piece: str) -> None:
        *lines, self._line = (self._line + piece).split("\n")
        for line in lines:
            self._read(_hide(self._key, line))

    @property
    def cost(self) -> float | None:
        """What the requests that it shows cost together, or None if that is not known of each."""
        costs = [cost for cost in self._streamed.values() if cost is not None]
        return sum(costs) if len(costs) == len(self._streamed) and not self._whole else None

    @property
    def session_tokens(self) -> int:
        """The output tokens of all requests since the session began, or 0 if the program did not get to say it."""
        return sum(model["outputTokens"] for model in self.result["modelUsage"].values()) if self.result else 0

    def _read(self, line: str) -> None:
        try:
            message = json.loads(line)
        except ValueError:
            return
        match message:
            case int():
                self.process = message
            case {"type": "system", "subtype": "init"}:
                self.session_saved = True
            case {"type": "stream_event", "event": event}:
                self._read_event(event)
            case {"type": "assistant", "message": {"id": answer, "content": blocks}, "parent_tool_use_id": parent}:
                self.error = message.get("error")
                # When a stream breaks off, Claude Code may ask for the answer in one piece.
                whole = parent is None and answer not in self._streamed and not self.error
                self._whole = self._whole or whole
                for block in blocks:
                    if block["type"] == "tool_use":
                        self._on_event(TurnEvent("tool", _describe(block["name"], block["input"])))
                    elif block["type"] == "text" and whole:
                        self._on_event(TurnEvent("text", block["text"]))
            case {"type": "result"}:
                self.result = message

    def _read_event(self, event: Mapping[str, Any]) -> None:
        match event:
            case {"type": "message_start", "message": {"id": answer}}:
                self._answer = answer
                self._streamed[answer] = None
            case {"type": "message_delta", "usage": {"cost": cost}}:
                self._streamed[self._answer] = cost
            case {"type": "message_delta", "provider_metadata": {"gateway": {"cost": str(cost)}}}:
                # Vercel AI Gateway says it here.
                self._streamed[self._answer] = float(cost)
            case {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}}:
                self._on_event(TurnEvent("text", text))


def _environment(agent: AgentSettings, endpoint: Endpoint) -> dict[str, str]:
    # A subagent may ask for one of these by name.
    models = {f"ANTHROPIC_DEFAULT_{name}_MODEL": agent.model for name in ("FABLE", "OPUS", "SONNET", "HAIKU")}
    return {
        **models,
        # It adds `/v1` itself.
        "ANTHROPIC_BASE_URL": endpoint.url.rstrip("/").removesuffix("/v1"),
        # Without any token it asks for a login. An API key in the image would be sent along.
        "ANTHROPIC_AUTH_TOKEN": endpoint.key or "none",
        "ANTHROPIC_API_KEY": "",
        "CLAUDE_CODE_EXTRA_BODY": json.dumps(dict(agent.options)),
        "CLAUDE_CODE_MAX_RETRIES": "3",
        # A turn would wait for a server that the agent left running.
        "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
        # It would keep notes in the home folder, and every later chat in the sandbox would be told of them.
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    }


def _input(message: str) -> str:
    """The message in the form in which Claude Code takes it as it is, and runs no command that it starts with."""
    content = {"role": "user", "content": message}
    return json.dumps({"type": "user", "message": content, "parent_tool_use_id": None, "client_composed": True}) + "\n"


def _may_pass(status: int | None, error: str | None) -> bool:
    """Whether a request that failed like this may work later. A lost connection has no status."""
    if status is None:
        return error in ("overloaded", "rate_limit", "server_error", "unknown")
    return status in (408, 429) or status >= 500


def _usage(tokens: Mapping[str, int], cost: float | None) -> Usage:
    return Usage(
        input_tokens=tokens["input_tokens"] + tokens["cache_creation_input_tokens"] + tokens["cache_read_input_tokens"],
        output_tokens=tokens["output_tokens"],
        cost_usd=cost,
    )


def _describe(tool: str, arguments: Mapping[str, Any]) -> str:
    telling = next((arguments[name] for name in _TELLING if name in arguments), None)
    return f"{tool}: {telling}" if telling else tool


def _hide(key: str | None, text: str) -> str:
    return text.replace(key, "[secret]") if key else text


def _ending(key: str | None, result: ExecResult) -> str:
    # The key is hidden first, because a cut through it would leave a part that nothing recognises.
    return f"exit code {result.exit_code}, {_hide(key, result.stderr).strip()[-1000:]}"
