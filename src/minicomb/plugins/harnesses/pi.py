"""The `pi` harness: runs Pi, an open-source agent program that works with any model, on this machine.

Pi (https://github.com/earendil-works/pi) decides how an agent works: its loop and its tools, repeating a request that
failed, giving the model its own reasoning back, and summing up a conversation that has become too long. This module
only connects it. `pi_tools.ts` runs inside Pi and asks for each command that Pi's tools need, and this module runs it
in the sandbox. So the model's key never enters the sandbox, which needs only bash and the usual small programs, such
as `base64`.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from minicomb.errors import MinicombError, SettingsError, TransientError
from minicomb.protocols import WORKSPACE, Endpoint, HarnessChat, Sandbox, Turn, TurnEvent, Usage
from minicomb.settings import AgentSettings

COMMAND_S = 10 * 60
"""How long a command may take when the model does not say."""
STOP_LIMIT_S = 10
VERSION_LIMIT_S = 60
OUTPUT_LENGTH = 20_000_000
"""How much of a command's output goes to Pi, which breaks when it gets some hundred million characters at once. The
longest file that `pi_tools.ts` reads has to fit in as base64."""
REASON_LENGTH = 1000
"""How much of an explanation goes into an error. Some services answer with a whole web page."""

SYSTEM = f"""\
You work on the files in {WORKSPACE}, on a Linux machine that you reach only through your tools. Do what the user \
asks, and look at the results before you rely on them. Nobody can answer questions while you work, so decide for \
yourself. A reply without a tool call ends your turn, so send one only when you are finished.

Each command runs in a new bash shell in {WORKSPACE}. Files stay for the next command, but `cd` and variables do not. \
There is no keyboard, so a command cannot ask for input. It is stopped after {COMMAND_S // 60} minutes, unless you \
give another timeout. Start anything that should go on after the command with `command > log 2>&1 &` and look at the \
log later. Without both redirections, what it prints may be lost, and printing may end it.
"""

ARGUMENTS = (
    *("--mode", "rpc", "--provider", "minicomb", "--thinking", "off", "--offline"),
    *("--extension", str(Path(__file__).with_name("pi_tools.ts")), "--no-builtin-tools"),
    # Neither the user's own Pi nor a file that lies about on this machine changes what an agent does.
    *("--no-extensions", "--no-skills", "--no-prompt-templates", "--no-themes", "--no-context-files", "--no-approve"),
)


class PiHarness:
    """Needs the `pi` command on this machine.

    Pi may send a failed request up to three more times. Minicomb can only repeat a whole turn, which is many requests,
    and the agent then forgets all that it learned in the turn.
    """

    def __init__(self) -> None:
        program = shutil.which("pi")
        if program is None:
            raise SettingsError(
                "there is no `pi` command, which the harness `pi` runs; install Node.js 22.19 or newer, and then Pi "
                "with `npm install -g --ignore-scripts @earendil-works/pi-coding-agent@1`"
            )
        self._program = program
        _check_version(program)

    async def open(self, sandbox: Sandbox, agent: AgentSettings, endpoint: Endpoint) -> HarnessChat:
        return _Chat(self._program, sandbox, agent, endpoint)


class _Chat:
    """Each turn is one run of Pi, which goes on with the session in a file.

    Pi only adds to that file, so a turn that failed is forgotten by cutting it back.
    """

    def __init__(self, program: str, sandbox: Sandbox, agent: AgentSettings, endpoint: Endpoint) -> None:
        self._temporary = TemporaryDirectory(prefix="minicomb-pi-", ignore_cleanup_errors=True)
        self._folder = Path(self._temporary.name)
        self._session = self._folder / "session.jsonl"
        self._command = (program, *ARGUMENTS, "--session", str(self._session), "--model", agent.model)
        self._env = _environment(self._folder, agent, endpoint)
        self._sandbox = sandbox
        self._model = agent.model
        self._key = endpoint.key

    async def turn(self, message: str, *, on_event: Callable[[TurnEvent], None]) -> Turn:
        before = self._session.stat().st_size if self._session.exists() else 0
        output = _Output(on_event)
        try:
            await self._run(message, output)
            return self._result(output)
        except Exception:  # Not a cancelled turn, which the chat remembers.
            if before:
                os.truncate(self._session, before)
            else:
                self._session.unlink(missing_ok=True)
            raise

    async def read_session(self) -> list[dict[str, Any]]:
        return await asyncio.to_thread(_entries, self._session)

    async def close(self) -> None:
        self._temporary.cleanup()

    async def _run(self, message: str, output: _Output) -> None:
        with (self._folder / "stderr").open("wb") as stderr:
            pi = await asyncio.create_subprocess_exec(
                *self._command,
                cwd=self._folder,
                env=self._env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=stderr,
                # A line can have any length, and Pi must not wait for us to read, not even while it is stopped.
                limit=sys.maxsize,
                # Ctrl-C then reaches only minicomb, which lets Pi save the session.
                start_new_session=True,
            )
        assert pi.stdout
        try:
            async with asyncio.TaskGroup() as commands:
                _send(pi, type="prompt", message=message)
                try:
                    async for line in pi.stdout:
                        if not line.endswith(b"\n"):
                            break  # Pi ended within it.
                        match json.loads(line):
                            case {"type": "extension_ui_request", "method": "input", "id": id, "placeholder": request}:
                                commands.create_task(self._execute(pi, id, json.loads(request)))
                            case {"type": "agent_settled"}:
                                return
                            case record:
                                output.read(record)
                except asyncio.CancelledError:
                    # Before the commands are stopped, or Pi would tell the model about it and go on.
                    _send(pi, type="abort")
                    raise
                # Pi broke off. The error also stops the command that it was waiting for.
                await _end(pi)
                raise self._early_end(pi.returncode or 0)
        except ExceptionGroup as failed:
            raise failed.exceptions[0] from None
        finally:
            await _end(pi)

    def _early_end(self, code: int) -> MinicombError:
        # A signal ended it, for example because this machine ran out of memory.
        kind = TransientError if code < 0 or code > 128 else MinicombError
        said = self._hide((self._folder / "stderr").read_text(errors="replace")).strip()
        return kind(f"Pi broke off: exit code {code}, {said[-REASON_LENGTH:]}")

    async def _execute(self, pi: asyncio.subprocess.Process, id: str, request: Mapping[str, Any]) -> None:
        """Run a command that Pi asks for, and send back what came of it."""
        given = request.get("timeout", 0)
        limit = given if given > 0 else COMMAND_S
        try:
            ended = await self._sandbox.exec(
                request["command"], cwd=WORKSPACE, stdin=request.get("stdin"), timeout_s=limit
            )
        except asyncio.CancelledError:
            _send(pi, type="extension_ui_response", id=id, cancelled=True)
            raise
        _send(
            pi,
            type="extension_ui_response",
            id=id,
            value=json.dumps(asdict(ended) | {"stdout": _shorten(ended.stdout)}),
        )

    def _result(self, output: _Output) -> Turn:
        if output.failure is not None:
            kind = TransientError if output.may_pass else MinicombError
            raise kind(f"Pi stopped: {self._hide(output.failure)[:REASON_LENGTH]}")
        if output.cut:
            raise MinicombError(
                f"{self._model} reached its output limit before the end of its reply; "
                "raise the limit in the agent's options, or let it think less"
            )
        return Turn(output.text, _total(output.spent))

    def _hide(self, text: str) -> str:
        return text.replace(self._key, "[secret]") if self._key else text


@dataclass
class _Output:
    """What Pi has printed in a turn."""

    on_event: Callable[[TurnEvent], None]
    spent: list[Usage] = field(default_factory=list)
    text: str = ""
    """The last reply."""
    cut: bool = False
    failure: str | None = None
    """Why there is no reply, unless Pi still finds a way out."""
    may_pass: bool = False
    """Whether the last request failed in a way that may go away."""

    def read(self, record: object) -> None:
        match record:
            case {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": text}}:
                self.on_event(TurnEvent("text", text))
            case {"type": "tool_execution_start", "toolName": tool, "args": arguments}:
                self.on_event(TurnEvent("tool", f"{tool}: {arguments.get('command') or arguments.get('path')}"))
            case {"type": "extension_ui_request", "method": "setStatus", "statusKey": "request", "statusText": report}:
                self._count(json.loads(report))
            case {"type": "message_end", "message": {"role": "assistant"} as reply}:
                self.text = "".join(block["text"] for block in reply["content"] if block["type"] == "text")
                self.cut = reply["stopReason"] == "length"
                self.failure = reply.get("errorMessage")
            case {"type": "compaction_end", "errorMessage": reason}:
                self.failure = reason
            case {"type": "extension_error", "error": reason} | {"type": "response", "error": reason}:
                raise MinicombError(f"Pi cannot work: {reason}")

    def _count(self, request: Mapping[str, Any]) -> None:
        self.may_pass = request["may_pass"]
        usage = request.get("usage")
        if usage is not None:
            spent = Usage(usage.get("prompt_tokens") or 0, usage.get("completion_tokens") or 0, usage.get("cost"))
            self.spent.append(spent)
            self.on_event(TurnEvent("usage", usage=spent))


def _check_version(program: str) -> None:
    """Refuse a Pi with which a turn may seem to work, but without the tokens and the cost, for example."""
    try:
        ended = subprocess.run(
            [program, "--version"], capture_output=True, text=True, errors="replace", timeout=VERSION_LIMIT_S
        )
        said = (ended.stdout + ended.stderr).strip()[:REASON_LENGTH] or "nothing"
        version = None if ended.returncode else re.match(r"(\d+)\.(\d+)\.", ended.stdout)
    except (OSError, subprocess.TimeoutExpired) as error:
        said, version = str(error), None
    if version is None or (int(version[1]), int(version[2])) < (1, 7):
        raise SettingsError(
            f"the harness `pi` needs Pi 1.7 or newer, but `{program} --version` says: {said}; "
            "update Pi with `npm install -g --ignore-scripts @earendil-works/pi-coding-agent@1`"
        )


def _shorten(output: str) -> str:
    """`output` with its middle cut out if it is too long. The model sees the end, and can look up the start.

    The end says so too, because Pi tells the model how many lines there are, and counts only what is left.
    """
    half = OUTPUT_LENGTH // 2
    if len(output) <= 2 * half:
        return output
    cut = f"{len(output) - 2 * half} characters are cut out"
    return f"{output[:half]}\n[{cut} here]\n{output[-half:]}\n[{cut} of the middle, so the count of lines is too low]"


def _environment(folder: Path, agent: AgentSettings, endpoint: Endpoint) -> dict[str, str]:
    """The variables of this machine, for example for a proxy, without those that configure the user's own Pi."""
    told = {
        "url": endpoint.url,
        "model": agent.model,
        "options": dict(agent.options),
        "system": SYSTEM,
        "workspace": WORKSPACE,
    }
    return {name: value for name, value in os.environ.items() if not name.startswith("PI_")} | {
        "PI_CODING_AGENT_DIR": str(folder / "agent"),
        "TMPDIR": str(folder),
        "MINICOMB_AGENT": json.dumps(told),
        # Pi wants one, also for a service that does not.
        "MINICOMB_KEY": endpoint.key or "none",
    }


def _entries(session: Path) -> list[dict[str, Any]]:
    """What Pi saved, without what repeats a text in another form: the diff of an edit, and the signature of the
    reasoning. Minicomb could not find a key there."""
    entries = []
    for line in session.read_bytes().splitlines() if session.exists() else []:
        with suppress(ValueError):  # Pi was killed while it wrote the last one.
            entries.append(json.loads(line))
    for entry in entries:
        message = entry.get("message", {})
        message.pop("details", None)  # Of a tool's result: the diff, and the end of a long output once more.
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            for name in [name for name in block if name.endswith("Signature")]:
                del block[name]
    return entries


def _send(pi: asyncio.subprocess.Process, **record: Any) -> None:
    assert pi.stdin
    pi.stdin.write(json.dumps(record).encode() + b"\n")


async def _end(pi: asyncio.subprocess.Process) -> None:
    """Close Pi's input, which makes it save the session and exit, and kill it if that takes too long."""
    try:
        with suppress(TimeoutError):
            async with asyncio.timeout(STOP_LIMIT_S):
                await pi.communicate()
    finally:
        if pi.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(pi.pid, signal.SIGKILL)
            await pi.wait()


def _total(spent: list[Usage]) -> Usage:
    """What `spent` adds up to. If one cost is unknown, so is the whole."""
    costs = [usage.cost_usd for usage in spent if usage.cost_usd is not None]
    return Usage(
        sum(usage.input_tokens for usage in spent),
        sum(usage.output_tokens for usage in spent),
        sum(costs) if len(costs) == len(spent) else None,
    )
