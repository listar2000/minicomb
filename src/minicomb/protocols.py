"""What a plug-in implements. Everything minicomb needs from the outside world passes through these classes.

A plug-in is named in the settings, by a built-in name or as `package.module:attribute`. Minicomb calls that
attribute with the table's `options` as keyword arguments, once in each run, and uses the object it returns. A harness
gets no arguments, because an agent's `options` are for its model.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

if TYPE_CHECKING:
    from minicomb.settings import AgentSettings

WORKSPACE = "/workspace"
"""Where an agent's sandbox holds the workspace. It is the agent's working folder."""

READING = "/reading"
"""Where an agent's sandbox holds the folders passed as `reading`, one folder for each name."""


@dataclass(frozen=True)
class Usage:
    """What a turn, a completion or a trial spent."""

    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    """None when the endpoint does not report it, also when only a part of the cost is known."""


# Sandboxes


@dataclass(frozen=True)
class SandboxSpec:
    """The sandbox to create. Give `image`, a registry reference, or `build`, a local folder with a Dockerfile."""

    image: str | None = None
    build: Path | None = None
    cpus: float = 2
    memory_mb: int = 4096
    network: bool = True
    env: Mapping[str, str] = field(default_factory=dict)
    lifetime_s: float = 6 * 3600
    """The provider stops the sandbox after this long, even if minicomb has died."""


@dataclass(frozen=True)
class ExecResult:
    exit_code: int
    stdout: str
    stderr: str


@runtime_checkable
class Sandbox(Protocol):
    """One running sandbox. Commands in it run as root, whatever user the image names. Its folders are given as absolute
    paths.

    `exec`, `upload` and `download` raise `TransientError` when the sandbox has ended, for example after its
    `lifetime_s`, also when it ends during the call. A platform may then report an ordinary exit code, such as 137, so a
    plug-in has to look.
    """

    async def exec(
        self,
        command: str,
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        stdin: str | None = None,
        timeout_s: float | None = None,
        on_output: Callable[[str], None] | None = None,
    ) -> ExecResult:
        """Run `command` in bash and wait for it.

        A nonzero exit is a result, not an error. On timeout the command is killed and the exit code is 124. When the
        call is cancelled, the command is killed too. `on_output` receives standard output as it arrives. Secrets
        belong in `env` or `stdin`, never in `command`.

        The call returns soon after the command itself has ended, even if a process that it left in the background
        holds the output open. That process goes on running, but what it still prints may be lost, and printing may end
        it. So its output must go to a file if it is to go on.

        Minicomb never retries this call itself, because the command may have done half its work.
        """
        ...

    async def upload(self, source: Path, target: str) -> None:
        """Make the sandbox folder `target` equal the local folder `source`, removing files `source` lacks."""
        ...

    async def download(self, source: str, target: Path) -> None:
        """Make the local folder `target` equal the sandbox folder `source`. File modes and links are kept.

        Raise `FileProblem` when there is no such folder in the sandbox.
        """
        ...

    async def stop(self) -> None:
        """Remove the sandbox. Stopping twice is fine."""
        ...


@runtime_checkable
class SandboxProvider(Protocol):
    """A platform that creates sandboxes, such as Docker or Modal."""

    async def create(self, spec: SandboxSpec) -> Sandbox:
        """Start a sandbox.

        Raise `TransientError` when the platform may accept the same request later, and `FileProblem` with the end of
        the build log when the Dockerfile does not build.
        """
        ...


# Models


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: Mapping[str, Any] | str
    """What the model wrote, as text, when that is not a JSON object."""


@dataclass(frozen=True)
class Message:
    """One message of a chat. An `assistant` message may carry tool calls; a `tool` message answers one."""

    role: Literal["system", "user", "assistant", "tool"]
    text: str
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None
    reasoning: Mapping[str, Any] | None = None
    """The `reasoning` of the completion that an `assistant` message came from."""


@dataclass(frozen=True)
class Tool:
    """A function the model may call. `parameters` is a JSON Schema."""

    name: str
    description: str
    parameters: Mapping[str, Any]


@dataclass(frozen=True)
class CompletionRequest:
    model: str
    messages: tuple[Message, ...]
    tools: tuple[Tool, ...] = ()
    schema: Mapping[str, Any] | None = None
    """A JSON Schema the reply should match. The endpoint asks for it; minicomb checks the reply itself."""
    options: Mapping[str, Any] = field(default_factory=dict)
    """Extra request fields from the settings, such as `temperature` or `reasoning`."""


@dataclass(frozen=True)
class Completion:
    text: str
    tool_calls: tuple[ToolCall, ...] = ()
    usage: Usage = Usage()
    cut: bool = False
    """Whether the model stopped only because it reached its output limit."""
    reasoning: Mapping[str, Any] | None = None
    """What the model thought, in a form that only the endpoint knows. When the model uses tools, send it back in the
    message of this completion. Without it, the model thinks everything through again after each result."""


@runtime_checkable
class Endpoint(Protocol):
    """A service that answers completion requests, such as Vercel AI Gateway."""

    url: str
    key: str | None

    async def complete(self, request: CompletionRequest, *, on_text: Callable[[str], None] | None = None) -> Completion:
        """Answer one request, passing text to `on_text` as it arrives.

        Raise `TransientError` for a rate limit, an overload, a server error, a lost connection, or an answer that
        stalls, so that nothing arrives for a while. Raise another `MinicombError` when the request is refused. Neither
        may show the key.
        """
        ...


# Harnesses


@dataclass(frozen=True)
class TurnEvent:
    """What an agent is doing within a turn.

    For `text`, the next piece of what it writes, as it arrives. For `tool`, a whole description of the tool it uses.
    For `usage`, what one request to the model spent, so that a long turn shows its cost as it grows. A harness that
    sends these sends one for every request, and one that does not know every request sends none. When there are any,
    they count for the turn, and `Turn.usage` does not.
    """

    kind: Literal["text", "tool", "usage"]
    text: str = ""
    usage: Usage = Usage()


@dataclass(frozen=True)
class Turn:
    """How a turn ended. `text` is the agent's last message."""

    text: str
    usage: Usage = Usage()
    """What this turn spent, without the turns before it."""


@runtime_checkable
class HarnessChat(Protocol):
    """One conversation of an agent. It remembers its earlier turns."""

    async def turn(self, message: str, *, on_event: Callable[[TurnEvent], None]) -> Turn:
        """Send a message and wait until the agent stops.

        Raise `TransientError` when the turn may work if sent again; the chat then forgets it. When the turn is
        cancelled, stop the agent in the sandbox; the chat then remembers the turn as far as it got. The chat must
        still be usable after both.
        """
        ...

    async def close(self) -> None: ...


@runtime_checkable
class KeepsSession(Protocol):
    """What a `HarnessChat` can do besides, so that the record shows how its agent worked."""

    async def read_session(self) -> Sequence[Mapping[str, Any]]:
        """Everything in the chat so far: what the agent thought, each tool call and what came back.

        Each entry is a JSON value in the harness's own form. Minicomb asks after each turn, also one that was stopped,
        and replaces each key in the texts before it saves them. It finds only a whole key, so leave out what the
        harness itself made of a text, such as a diff, where each line of a key has a sign in front.
        """
        ...


@runtime_checkable
class Harness(Protocol):
    """A program that lets a model work inside a sandbox, such as Claude Code."""

    async def open(self, sandbox: Sandbox, agent: AgentSettings, endpoint: Endpoint) -> HarnessChat:
        """Start a conversation whose working folder is `WORKSPACE`, installing the program if needed.

        Pass `agent.options` on with every request to the model.
        """
        ...


# Trials


@dataclass(frozen=True)
class Trial:
    """One graded try at a Harbor task.

    A trial is valid when it has a reward. `error` says why a trial has none.
    """

    reward: float | None
    folder: Path
    """The folder Harbor made for it: `result.json`, `agent/` with what the solver did, `verifier/` with what the tests
    printed, and `artifacts/`. If the task has steps, each has its own three folders in `steps/<name>/`."""
    error: str | None = None
    usage: Usage | None = None
    """What the solver spent. None, or a `cost_usd` of None, means that it is unknown, never that it is zero."""

    @property
    def valid(self) -> bool:
        return self.reward is not None

    @property
    def passed(self) -> bool:
        return self.reward is not None and self.reward >= 1


@runtime_checkable
class TrialRunner(Protocol):
    """Runs Harbor tasks: a solver works in the task's environment, then the task's tests grade it."""

    async def run(
        self, task: Path, solver: AgentSettings | None, endpoint: Endpoint | None, *, times: int, out: Path
    ) -> Sequence[Trial]:
        """Run `times` trials at once and return one `Trial` for each, with their folders under `out`.

        `solver` is the agent that tries the task, and `endpoint` the service it uses. docs/settings.md says what each
        of its settings means here. Both are None to run the task's own `solution/solve.sh`. `tests/` is for grading,
        so a solver must not find it.

        Give no reward to a trial that the solver's service spoiled, even if the tests graded it. Raise
        `TransientError` when the platform failed; minicomb then runs all the trials again.
        """
        ...
