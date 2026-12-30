"""What a plug-in implements. Everything minicomb needs from the outside world passes through these classes.

A plug-in is named in the settings, by a built-in name or as `package.module:attribute`. Minicomb calls that
attribute with the table's `options` as keyword arguments, once in each run, and uses the object it returns. A harness
gets no arguments, because an agent's `options` are for the program that it runs.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

if TYPE_CHECKING:
    from minicomb.settings import AgentSettings

WORKSPACE = "/workspace"
"""Where an agent's sandbox holds the workspace. It is the agent's working folder."""

READING = "/reading"
"""Where an agent's sandbox holds the folders passed as `reading`, one folder for each name."""

MEMORY = "/memory"
"""Where an agent's sandbox holds what the harness has to know in the next reply of the session."""


@dataclass(frozen=True)
class Usage:
    """What a reply, a completion or a trial spent."""

    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    """None when nobody says what it cost, also when only a part of the cost is known. Minicomb then works it out from
    the tokens and public prices, if there is one for the model."""
    is_estimate: bool = False
    """Whether `cost_usd` may differ from what the service asks, because it comes from someone else's list of prices."""
    cache_read_tokens: int = 0
    """How many of the `input_tokens` the service still knew from an earlier request. They cost much less."""
    cache_write_tokens: int = 0
    """How many of the `input_tokens` it stored for a later request. For some models they cost more."""
    is_sum: bool = False
    """Whether it adds up several requests. Many models cost more for a long request, and a sum looks like one."""


# Sandboxes


@dataclass(frozen=True)
class SandboxSpec:
    """The sandbox to create. Give `image`, a registry reference, or `build`, a local folder with a Dockerfile."""

    image: str | None = None
    build: Path | None = None
    cpus: float = 2
    memory_mb: int = 4096
    network: bool = True
    reachable: tuple[str, ...] = ()
    """The only hosts that can be reached when `network` is False, over HTTPS. Agents need the services of their models.
    A provider that cannot do this raises `SettingsError`, rather than open or close the whole network."""
    env: Mapping[str, str] = field(default_factory=dict)
    setup: str = ""
    """A bash script to run on top of the image, as root and with a network. The provider keeps what comes of it for the
    next sandbox with the same image and script, because hundreds may start at once. The script does not get `env`."""
    lifetime_s: float = 6 * 3600
    """The provider stops the sandbox after this long, even if minicomb has died."""
    saved: str | None = None
    """What `Sandbox.save` returned, to start with the folder that it saved. Only for a provider that has `saves`. The
    provider may then keep the image, size and network of the sandbox that was saved. Raise `SaveGone` when there is no
    such save."""


@dataclass(frozen=True)
class ExecResult:
    exit_code: int
    stdout: str
    stderr: str


@runtime_checkable
class Sandbox(Protocol):
    """One running sandbox. Commands in it run as root, whatever user the image names. Its folders are given as absolute
    paths.

    Every method but `stop` raises `SandboxEnded` when the sandbox has ended, for example after its `lifetime_s`, also
    when it ends during the call. A platform may then report an ordinary exit code, such as 137, so a plug-in has to
    look.
    """

    id: str
    """The name that the platform has for it."""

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
        call is cancelled, the command is killed too. In both cases, everything else that runs in the sandbox may end
        with it. `on_output` receives standard output as it arrives. Secrets belong in `env` or `stdin`, never in
        `command`.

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

    async def save(self, folder: str, keep_s: float) -> str:
        """Keep a copy of a folder at the provider for this long, and return what `SandboxSpec.saved` takes. Commands go
        on running meanwhile. A file that did not change since `sync` is whole in the copy. Only called when the
        provider has `saves`."""
        ...

    async def restart(self) -> None:
        """End everything that runs in the sandbox, and keep its files. Its `lifetime_s` may start again. Only called
        when the provider has no `mounts`."""
        ...

    async def stop(self) -> None:
        """Remove the sandbox. Stopping twice is fine."""
        ...


@runtime_checkable
class SandboxProvider(Protocol):
    """A platform that creates sandboxes, such as Docker or Modal."""

    mounts: bool
    """Whether root in its sandboxes may do all that root may do on a Linux machine, such as mount file systems and make
    networks and control groups. Then one sandbox can hold all views of an item."""
    saves: bool
    """Whether it has `Sandbox.save`. Otherwise an item starts again from nothing when its sandbox is lost."""

    async def create(self, spec: SandboxSpec) -> Sandbox:
        """Start a sandbox.

        Raise `TransientError` when the platform may accept the same request later, or with the end of the log when
        `setup` fails, because it downloads things. Raise `FileProblem` with the end of the log when the Dockerfile does
        not build.
        """
        ...

    async def stop(self, id: str) -> None:
        """Remove the sandbox with this ID, which an earlier run may have left. It is fine if it is gone."""
        ...

    async def forget(self, saved: str) -> None:
        """Delete a save. It is fine if it is gone. Newer saves stay whole."""
        ...


# Models


@dataclass(frozen=True)
class Message:
    """One message of a session."""

    role: Literal["system", "user", "assistant"]
    text: str


@dataclass(frozen=True)
class CompletionRequest:
    model: str
    messages: tuple[Message, ...]
    schema: Mapping[str, Any] | None = None
    """A JSON Schema the reply should match. The endpoint asks for it; minicomb checks the reply itself."""
    options: Mapping[str, Any] = field(default_factory=dict)
    """Extra request fields from the settings, such as `temperature` or `reasoning`."""


@dataclass(frozen=True)
class Completion:
    text: str
    usage: Usage = Usage()
    cut: bool = False
    """Whether the model stopped only because it reached its output limit."""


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
class ReplyEvent:
    """What happened in an agent's reply.

    - `text`: the agent wrote `text`. A whole message at a time is enough. Word by word, the output of a few hundred
      agents keeps a processor busy.
    - `tool`: the agent uses a tool, and `text` describes it.
    - `usage`: what was spent since the last such event. A reply without any counts as one whose cost is unknown.
    - `done`: the reply is over, and `text` is the agent's last message.
    - `failed`: the reply broke off, and `text` says why. `may_pass` says whether it may work
      if the message is sent again.

    If a program goes on after a `done` or a `failed`, the last one counts.
    """

    kind: Literal["text", "tool", "usage", "done", "failed"]
    text: str = ""
    usage: Usage = Usage()
    may_pass: bool = False


@runtime_checkable
class Harness(Protocol):
    """A program that lets a model work inside a sandbox, such as Claude Code.

    A harness only describes its program: how to install it, how to run it for one reply, and how to read what it
    prints. Minicomb does everything else around the reply, and in the same way for each: it starts and stops the
    program, copies the workspace, sends a message again, keeps the session and replaces keys. The program itself makes
    the calls to the model. It knows the providers and their models, signs in, writes the requests, and
    says what they cost.

    All sessions of a run use the same object, so it must not remember anything about one of them.
    """

    install: str
    """A bash script that installs the program in the image. It runs as root, with a network and `curl`, and ends at the
    first command that fails. It has to install a fixed version, because its result is kept."""

    run: str
    """A bash script for one reply. It gets the message as its standard input, and starts in `WORKSPACE`. It has these
    variables:

    - `MODEL`, the ID of the model
    - `MODEL_PROVIDER`, the service that has the model: `vercel` or `bedrock`, which a program may know by itself, or
      nothing for any other, which has only an address
    - `MODEL_REGION`, the region of `bedrock`, or nothing
    - `MODEL_URL`, the address of the service
    - `MODEL_KEY`, its key, or nothing when it has none
    - `MODEL_OPTIONS`, a JSON object with the agent's `options`, which are the program's own settings
    - `MEMORY`, a folder that is empty before the first reply and stays until the end of the session

    They are not exported, so the program and the agent's commands see only what the script passes on.

    The session has to go on where the last reply ended, so whatever that takes belongs in `$MEMORY`. The last reply may
    have broken off at any point, so the program has to cope with what that left in the folder, such as half a line. To
    stop a reply, minicomb interrupts the program as Ctrl-C does. The program has ten seconds to save what it did. Then
    everything that the reply started is killed.
    """

    session: str | None
    """Which file in `$MEMORY` tells how the agent worked: what it thought, each tool call and what came back. The path
    may contain `*`. Each line of the file is a JSON object, in the program's own form. None when there is no such file.

    Minicomb saves it after each reply, also after one that was stopped, and replaces the keys in it. It finds only a
    whole key, so the file should not repeat a text in another form."""

    def read(self, output: AsyncIterator[str]) -> AsyncIterator[ReplyEvent]:
        """Turn what `run` prints into events, usually as an async generator. `output` gives each line as it arrives,
        without its end.

        When neither a `done` nor a `failed` comes of it, the reply has failed, and the error shows the end of what the
        program printed as standard error.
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
        self,
        task: Path,
        solver: AgentSettings | None,
        endpoint: Endpoint | None,
        *,
        times: int,
        out: Path,
        on_ended: Callable[[int], None] | None = None,
    ) -> Sequence[Trial]:
        """Run `times` trials at once and return one `Trial` for each, with their folders under `out`.

        `solver` is the agent that tries the task, and `endpoint` the service that has its model. docs/settings.md says
        what each of its settings means here. Both are None to run the task's own `solution/solve.sh`. `tests/` is for
        grading, so a solver must not find it.

        Call `on_ended` with the number of trials that have ended, each time it changes, so that a person sees how far
        they are. A runner that does not know the number need not call it.

        Give no reward to a trial that the solver's service spoiled, even if the tests graded it. Repeating a trial
        that the platform spoiled is the runner's own work. Raise `TransientError` only when there are no results to
        return; minicomb then runs all the trials again.
        """
        ...
