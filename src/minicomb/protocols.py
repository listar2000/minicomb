"""What a plug-in implements. Everything minicomb needs from the outside world passes through these classes.

A plug-in is named in the settings, by a built-in name or as `package.module:attribute`. Minicomb calls that
attribute with the table's `options` as keyword arguments, once in each run, and uses the object it returns. A harness
gets no arguments, because an agent's `options` are for the program that it runs.
"""

from __future__ import annotations

import math
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

__all__ = [
    "MEMORY",
    "READING",
    "WORKSPACE",
    "Completion",
    "CompletionRequest",
    "DecisionEndpoint",
    "DecisionRequest",
    "Decisions",
    "Endpoint",
    "ExecResult",
    "Harness",
    "Message",
    "ReplyEvent",
    "Sandbox",
    "SandboxProvider",
    "SandboxSpec",
    "Usage",
    "usage_in",
]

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
    """None when nobody says what it cost, also when only a part of the cost is known. For an
    agent, LLM or decider that it runs itself, minicomb then works it out from the tokens and the public price, if there
    is one."""
    is_estimate: bool = False
    """Whether `cost_usd` may differ from what the service asks, because it comes from someone else's list of prices."""
    cache_read_tokens: int = 0
    """How many of the `input_tokens` the service still knew from an earlier request. They cost much less."""
    cache_write_tokens: int = 0
    """How many of the `input_tokens` it stored for a later request. For some models they cost more."""
    is_sum: bool = False
    """Whether it adds up several requests. Many models cost more for a long request, and a sum looks like one."""


def usage_in(answer: Mapping[str, Any]) -> Usage:
    """What a service says that an answer of a model spent. `answer` is the JSON that has its `usage`, in the
    form of chat completions, Anthropic's Messages API, OpenAI's Responses API or decisions."""
    usage = answer.get("usage") or {}
    of_input = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
    names = ("cached_tokens", "prompt_cache_hit_tokens", "cache_read_input_tokens")  # Kimi, DeepSeek and Anthropic.
    read = of_input.get("cached_tokens") or next(filter(None, map(usage.get, names)), 0)
    written = of_input.get("cache_write_tokens") or usage.get("cache_creation_input_tokens") or 0
    # Only the Messages API counts these beside the input.
    apart = 0 if of_input or "prompt_tokens" in usage else read + written
    return Usage(
        input_tokens=(usage.get("prompt_tokens") or usage.get("input_tokens") or 0) + apart,
        output_tokens=usage.get("completion_tokens") or usage.get("output_tokens") or 0,
        cost_usd=_cost_in(answer),
        cache_read_tokens=read,
        cache_write_tokens=written,
    )


def _cost_in(answer: Mapping[str, Any]) -> float | None:
    # Vercel AI Gateway says it beside the `usage`, as a text.
    apart = (answer.get("provider_metadata") or {}).get("gateway") or {}
    costs: tuple[Any, ...] = ((answer.get("usage") or {}).get("cost"), apart.get("gatewayCost"), apart.get("cost"))
    for cost in costs:
        with suppress(TypeError, ValueError):  # A proxy may write anything there.
            if not isinstance(cost, bool) and 0 <= float(cost) < math.inf:
                return float(cost)
    return None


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
    next sandbox with the same image and script. The script does not get `env`."""
    lifetime_s: float = 6 * 3600
    """The provider stops the sandbox after this long, even if minicomb has died."""
    saved: str | None = None
    """What `Sandbox.save` returned, to start with the folder that it saved. The provider may then keep the image,
    size and network of the sandbox that was saved. Raise `SaveGone` when there is no such save."""
    kept: str | None = None
    """The folder that `Sandbox.save` will be called with. Only the machine of an item has one, on which all its
    agents work. So there, root has to be able to do all that root may do on a Linux machine, such as mount file systems
    and make networks and control groups. A sandbox with only `saved` is to read the save, maybe while the machine that
    made it still runs."""
    privileged: bool = False
    """Whether an agent in it is to have all rights on it, so that Docker works there. Only given to
    `check(...)`, which built-in providers have, before a run starts."""


@dataclass(frozen=True)
class ExecResult:
    """How a command ended."""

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
        with it, but not in one with `SandboxSpec.kept`. `on_output` receives standard output as it arrives. Secrets
        belong in `env` or `stdin`, never in `command`.

        The call returns soon after the command itself has ended, even if a process that it left in the background
        holds the output open. That process goes on running, but what it still prints may be lost, and printing may end
        it. So its output must go to a file if it is to go on.

        Minicomb never retries this call itself, because the command may have done half its work.
        """
        ...

    async def upload(self, source: Path, target: str) -> None:
        """Make the sandbox folder `target` equal the local folder `source`, removing files `source` lacks. File
        modes and links are kept."""
        ...

    async def download(self, source: str, target: Path) -> None:
        """Make the local folder `target` equal the sandbox folder `source`. File modes and links are kept.

        Raise `FileProblem` when there is no such folder in the sandbox.
        """
        ...

    async def save(self, folder: str, keep_s: float) -> str:
        """Keep a copy of a folder at the provider for this long, and return what `SandboxSpec.saved` takes. Commands go
        on running meanwhile. A file that did not change since `sync` is whole in the copy. If a save is no copy, but
        the disk with which the sandbox goes on working, the provider has `saves_in_place = True`."""
        ...

    async def stop(self) -> None:
        """Remove the sandbox. Stopping twice is fine."""
        ...


@runtime_checkable
class SandboxProvider(Protocol):
    """A platform that creates sandboxes, such as Docker or Modal."""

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
    """What an endpoint is asked: the messages of a session, of which the last one wants a reply."""

    model: str
    messages: tuple[Message, ...]
    schema: Mapping[str, Any] | None = None
    """A JSON Schema the reply should match, always of an object. The endpoint asks for it; minicomb checks the reply
    itself."""
    options: Mapping[str, Any] = field(default_factory=dict)
    """Extra request fields from the settings, such as `temperature` or `reasoning`."""
    session: str = ""
    """An ID that all requests of the session share, and no other session has. A service can then send them all to the
    same cache."""
    company: str = ""
    """The only one that may answer, if the service has several companies behind the model. It is the one that the
    settings name, or the one that gave the first answer of the session."""


@dataclass(frozen=True)
class Completion:
    """What an endpoint answers."""

    text: str
    usage: Usage = Usage()
    cut: bool = False
    """Whether the model stopped only because it reached its output limit."""
    company: str = ""
    """Who answered, if the service has several companies behind the model."""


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


# Deciders


@dataclass(frozen=True)
class YesNo:
    """A question that is answered with yes or no, such as "Can a script solve it?"."""

    question: str
    yes: str = ""
    """When it is a yes, if the question does not make that clear."""
    no: str = ""


@dataclass(frozen=True)
class Choice:
    """A question with a fixed set of answers, of which one is right."""

    question: str
    options: Mapping[str, str] | Sequence[str]
    """The answers, each with what it means, or only their names. A last one such as "none of these" gives a text that
    fits nowhere a place to go."""

    def __post_init__(self) -> None:
        if not self.options or isinstance(self.options, str):
            raise ValueError("a Choice needs a list or a dictionary of options")


@dataclass(frozen=True)
class Score:
    """A question about how much or how well, on a scale of your own."""

    question: str
    levels: Sequence[str]
    """What each level means, from the lowest to the highest, at least two."""

    def __post_init__(self) -> None:
        if isinstance(self.levels, str) or len(self.levels) < 2:
            raise ValueError("a Score needs a list of at least two levels, from the lowest to the highest")


type Question = YesNo | Choice | Score


@dataclass(frozen=True)
class Answer:
    """What a decider answers to one question. Read `yes`, `choice` or `score`, whichever fits the question."""

    kind: Literal["yes", "choice", "score"]
    """Which of the three it has."""
    value: float | str
    """What that one gives, for code that treats all questions alike."""
    probabilities: Mapping[str, float] = field(default_factory=dict)
    """For a `Choice`, how likely each option is, and for a `Score`, each level. Empty for a `YesNo`, where `yes`
    says it all, and when the service does not tell."""

    @property
    def yes(self) -> float:
        """For a `YesNo`: how likely a yes is, from 0 to 1."""
        return self._read("yes")

    @property
    def choice(self) -> str:
        """For a `Choice`: the name of the most likely option."""
        return self._read("choice")

    @property
    def score(self) -> float:
        """For a `Score`: from 0 for the first level to 1 for the second, and so on. It is the average over all levels,
        so it can lie between two."""
        return self._read("score")

    def _read(self, kind: str) -> Any:
        if kind != self.kind:
            raise TypeError(f"this answer has a `{self.kind}` and no `{kind}`, because of the kind of its question")
        return self.value


@dataclass(frozen=True)
class DecisionRequest:
    """What an endpoint is asked for a decider."""

    model: str
    about: str | Mapping[str, Any]
    """What the questions are about: a text, or JSON."""
    questions: Mapping[str, Question]
    """By the name that each answer gets too."""
    options: Mapping[str, Any] = field(default_factory=dict)
    """Extra request fields from the settings."""


@dataclass(frozen=True)
class Decisions:
    """What an endpoint answers for a decider."""

    answers: Mapping[str, Answer]
    """By the names of the questions. One that the model refused is missing, and then minicomb raises an error."""
    usage: Usage = Usage()


@runtime_checkable
class DecisionEndpoint(Protocol):
    """A service with decision models. The class may be an `Endpoint` too, if the service also has other models."""

    url: str
    key: str | None

    async def decide(self, request: DecisionRequest) -> Decisions:
        """Answer all questions of one request. The errors are those of `Endpoint.complete`."""
        ...


# Harnesses


@dataclass(frozen=True)
class ReplyEvent:
    """What happened in an agent's reply.

    - `text`: the agent wrote `text`. A whole message at a time is enough.
    - `tool`: the agent uses a tool, and `text` describes it.
    - `usage`: what the program says that it spent since the last such event. It counts only if the program did not use
      `MODEL_URL`, because minicomb sees for itself what went through there.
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
    program, copies the workspace, sends a message again, keeps the session and replaces keys. The program itself writes
    the requests to the model, and sends them to `MODEL_URL`. From there, minicomb passes each one on to the provider,
    adds the key, keeps the session with one company, and notes what the answer cost.

    All sessions of a run use the same object, so it must not remember anything about one of them.
    """

    install: str
    """A bash script that installs the program in the image. It runs as root, with a network and `curl`, and ends at the
    first command that fails. It has to install a fixed version, because its result is kept."""

    run: str
    """A bash script for one reply. It gets the message as its standard input, and starts in `WORKSPACE`. It has these
    variables:

    - `MODEL`, the ID of the model
    - `MODEL_PROVIDER`, the service that has the model, if it is a built-in provider such as `vercel`. The program may
      know it by itself. It is nothing for any other, which has only an address
    - `MODEL_REGION`, the region of `bedrock`, or nothing
    - `MODEL_URL`, an address in the sandbox that leads to the service. For `bedrock`, it is the service's own
    - `MODEL_KEY`, which is `none`, for a program that insists on a key. For `bedrock`, it is the real one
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
        without its end. When something kills the program, the output ends anywhere, also within a line.

        When neither a `done` nor a `failed` comes of it, the reply has failed, and the error shows the end of what the
        program printed as standard error.
        """
        ...
