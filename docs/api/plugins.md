# Writing a plug-in

<!-- scripts/api_pages.py makes this page from the docstrings in src/minicomb. Change them, not the page. -->

[All names](README.md) has the list of this and the other pages.

## class Sandbox

```python
from minicomb.protocols import Sandbox
```

One running sandbox. Commands in it run as root, whatever user the image names. Its folders are given as absolute paths.

Every method but [`stop`](plugins.md#sandboxstop) raises [`SandboxEnded`](plugins.md#class-sandboxended) when the sandbox has ended, for example after its `lifetime_s`, also when it ends during the call. A platform may then report an ordinary exit code, such as 137, so a plug-in has to look.

- `Sandbox.id: str`: The name that the platform has for it.

### Sandbox.exec

```python
async def exec(
    self,
    command: str,
    *,
    cwd: str | None = None,
    env: Mapping[str, str] | None = None,
    stdin: str | None = None,
    timeout_s: float | None = None,
    on_output: Callable[[str], None] | None = None,
) -> ExecResult: ...
```

Run `command` in bash and wait for it.

A nonzero exit is a result, not an error. On timeout the command is killed and the exit code is 124. When the call is cancelled, the command is killed too. In both cases, everything else that runs in the sandbox may end with it, but not in one with `SandboxSpec.kept`. `on_output` receives standard output as it arrives. Secrets belong in `env` or `stdin`, never in `command`.

The call returns soon after the command itself has ended, even if a process that it left in the background holds the output open. That process goes on running, but what it still prints may be lost, and printing may end it. So its output must go to a file if it is to go on.

Minicomb never retries this call itself, because the command may have done half its work.

### Sandbox.upload

```python
async def upload(self, source: Path, target: str) -> None: ...
```

Make the sandbox folder `target` equal the local folder `source`, removing files `source` lacks. File modes and links are kept.

### Sandbox.download

```python
async def download(self, source: str, target: Path) -> None: ...
```

Make the local folder `target` equal the sandbox folder `source`. File modes and links are kept.

Raise [`FileProblem`](pipelines.md#class-fileproblem) when there is no such folder in the sandbox.

### Sandbox.save

```python
async def save(self, folder: str, keep_s: float) -> str: ...
```

Keep a copy of a folder at the provider for this long, and return what `SandboxSpec.saved` takes. Commands go on running meanwhile. A file that did not change since `sync` is whole in the copy. If a save is no copy, but the disk with which the sandbox goes on working, the provider has `saves_in_place = True`.

### Sandbox.stop

```python
async def stop(self) -> None: ...
```

Remove the sandbox. Stopping twice is fine.

## class SandboxProvider

```python
from minicomb.protocols import SandboxProvider
```

A platform that creates sandboxes, such as Docker or Modal.

### SandboxProvider.create

```python
async def create(self, spec: SandboxSpec) -> Sandbox: ...
```

Start a sandbox.

Raise [`TransientError`](pipelines.md#class-transienterror) when the platform may accept the same request later, or with the end of the log when `setup` fails, because it downloads things. Raise [`FileProblem`](pipelines.md#class-fileproblem) with the end of the log when the Dockerfile does not build.

### SandboxProvider.stop

```python
async def stop(self, id: str) -> None: ...
```

Remove the sandbox with this ID, which an earlier run may have left. It is fine if it is gone.

### SandboxProvider.forget

```python
async def forget(self, saved: str) -> None: ...
```

Delete a save. It is fine if it is gone. Newer saves stay whole.

## class Completion

```python
from minicomb.protocols import Completion

Completion(
    text: str,
    usage: Usage = Usage(),
    cut: bool = False,
    company: str = "",
)
```

What an endpoint answers.

- `completion.text: str`
- `completion.usage: Usage`
- `completion.cut: bool`: Whether the model stopped only because it reached its output limit.
- `completion.company: str`: Who answered, if the service has several companies behind the model.

## class CompletionRequest

```python
from minicomb.protocols import CompletionRequest

CompletionRequest(
    model: str,
    messages: tuple[Message, ...],
    schema: Mapping[str, Any] | None = None,
    options: Mapping[str, Any] = {},
    session: str = "",
    company: str = "",
)
```

What an endpoint is asked: the messages of a session, of which the last one wants a reply.

- `CompletionRequest.model: str`
- `CompletionRequest.messages: tuple[Message, ...]`
- `CompletionRequest.schema: Mapping[str, Any] | None`: A JSON Schema the reply should match, always of an object. The endpoint asks for it; minicomb checks the reply itself.
- `CompletionRequest.options: Mapping[str, Any]`: Extra request fields from the settings, such as `temperature` or `reasoning`.
- `CompletionRequest.session: str`: An ID that all requests of the session share, and no other session has. A service can then send them all to the same cache.
- `CompletionRequest.company: str`: The only one that may answer, if the service has several companies behind the model. It is the one that the settings name, or the one that gave the first answer of the session.

## class DecisionEndpoint

```python
from minicomb.protocols import DecisionEndpoint
```

A service with decision models. The class may be an [`Endpoint`](plugins.md#class-endpoint) too, if the service also has other models.

- `DecisionEndpoint.url: str`
- `DecisionEndpoint.key: str | None`

### DecisionEndpoint.decide

```python
async def decide(self, request: DecisionRequest) -> Decisions: ...
```

Answer all questions of one request. The errors are those of [`Endpoint.complete`](plugins.md#endpointcomplete).

## class DecisionRequest

```python
from minicomb.protocols import DecisionRequest

DecisionRequest(
    model: str,
    about: str | Mapping[str, Any],
    questions: Mapping[str, YesNo | Choice | Score],
    options: Mapping[str, Any] = {},
)
```

What an endpoint is asked for a decider.

- `DecisionRequest.model: str`
- `DecisionRequest.about: str | Mapping[str, Any]`: What the questions are about: a text, or JSON.
- `DecisionRequest.questions: Mapping[str, Question]`: By the name that each answer gets too.
- `DecisionRequest.options: Mapping[str, Any]`: Extra request fields from the settings.

## class Decisions

```python
from minicomb.protocols import Decisions

Decisions(answers: Mapping[str, Answer], usage: Usage = Usage())
```

What an endpoint answers for a decider.

- `decisions.answers: Mapping[str, Answer]`: By the names of the questions. One that the model refused is missing, and then minicomb raises an error.
- `decisions.usage: Usage`

## class Endpoint

```python
from minicomb.protocols import Endpoint
```

A service that answers completion requests, such as Vercel AI Gateway.

- `Endpoint.url: str`
- `Endpoint.key: str | None`

### Endpoint.complete

```python
async def complete(
    self,
    request: CompletionRequest,
    *,
    on_text: Callable[[str], None] | None = None,
) -> Completion: ...
```

Answer one request, passing text to `on_text` as it arrives.

Raise [`TransientError`](pipelines.md#class-transienterror) for a rate limit, an overload, a server error, a lost connection, or an answer that stalls, so that nothing arrives for a while. Raise another [`MinicombError`](pipelines.md#class-minicomberror) when the request is refused. Neither may show the key.

## class ExecResult

```python
from minicomb.protocols import ExecResult

ExecResult(exit_code: int, stdout: str, stderr: str)
```

How a command ended.

- `ExecResult.exit_code: int`
- `ExecResult.stdout: str`
- `ExecResult.stderr: str`

## class Harness

```python
from minicomb.protocols import Harness
```

A program that lets a model work inside a sandbox, such as Claude Code.

A harness only describes its program: how to install it, how to run it for one reply, and how to read what it prints. Minicomb does everything else around the reply, and in the same way for each: it starts and stops the program, copies the workspace, sends a message again, keeps the session and replaces keys. The program itself writes the requests to the model, and sends them to `MODEL_URL`. From there, minicomb passes each one on to the provider, adds the key, keeps the session with one company, and notes what the answer cost.

All sessions of a run use the same object, so it must not remember anything about one of them.

- `Harness.install: str`: A bash script that installs the program in the image. It runs as root, with a network and `curl`, and ends at the first command that fails. It has to install a fixed version, because its result is kept.
- `Harness.run: str`: A bash script for one reply. It gets the message as its standard input, and starts in [`WORKSPACE`](plugins.md#workspace). It has these variables:

  - `MODEL`, the ID of the model
  - `MODEL_PROVIDER`, the service that has the model, if it is a built-in provider such as `vercel`. The program may know it by itself. It is nothing for any other, which has only an address
  - `MODEL_REGION`, the region of `bedrock`, or nothing
  - `MODEL_URL`, an address in the sandbox that leads to the service. For `bedrock`, it is the service's own
  - `MODEL_KEY`, which is `none`, for a program that insists on a key. For `bedrock`, it is the real one
  - `MODEL_OPTIONS`, a JSON object with the agent's `options`, which are the program's own settings
  - [`MEMORY`](plugins.md#memory), a folder that is empty before the first reply and stays until the end of the session

  They are not exported, so the program and the agent's commands see only what the script passes on.

  The session has to go on where the last reply ended, so whatever that takes belongs in `$MEMORY`. The last reply may have broken off at any point, so the program has to cope with what that left in the folder, such as half a line. To stop a reply, minicomb interrupts the program as Ctrl-C does. The program has ten seconds to save what it did. Then everything that the reply started is killed.
- `Harness.session: str | None`: Which file in `$MEMORY` tells how the agent worked: what it thought, each tool call and what came back. The path may contain `*`. Each line of the file is a JSON object, in the program's own form. None when there is no such file.

  Minicomb saves it after each reply, also after one that was stopped, and replaces the keys in it. It finds only a whole key, so the file should not repeat a text in another form.

### Harness.read

```python
def read(self, output: AsyncIterator[str]) -> AsyncIterator[ReplyEvent]: ...
```

Turn what `run` prints into events, usually as an async generator. `output` gives each line as it arrives, without its end. When something kills the program, the output ends anywhere, also within a line.

When neither a `done` nor a `failed` comes of it, the reply has failed, and the error shows the end of what the program printed as standard error.

## MEMORY

```python
from minicomb.protocols import MEMORY
```

Where an agent's sandbox holds what the harness has to know in the next reply of the session.

It is `'/memory'`.

## class Message

```python
from minicomb.protocols import Message

Message(role: Literal['system', 'user', 'assistant'], text: str)
```

One message of a session.

- `message.role: Literal['system', 'user', 'assistant']`
- `message.text: str`

## READING

```python
from minicomb.protocols import READING
```

Where an agent's sandbox holds the folders passed as `reading`, one folder for each name.

It is `'/reading'`.

## class ReplyEvent

```python
from minicomb.protocols import ReplyEvent

ReplyEvent(
    kind: Literal['text', 'tool', 'usage', 'done', 'failed'],
    text: str = "",
    usage: Usage = Usage(),
    may_pass: bool = False,
)
```

What happened in an agent's reply.

- `text`: the agent wrote `text`. A whole message at a time is enough.
- `tool`: the agent uses a tool, and `text` describes it.
- `usage`: what the program says that it spent since the last such event. It counts only if the program did not use `MODEL_URL`, because minicomb sees for itself what went through there.
- `done`: the reply is over, and `text` is the agent's last message.
- `failed`: the reply broke off, and `text` says why. `may_pass` says whether it may work if the message is sent again.

If a program goes on after a `done` or a `failed`, the last one counts.

- `ReplyEvent.kind: Literal['text', 'tool', 'usage', 'done', 'failed']`
- `ReplyEvent.text: str`
- `ReplyEvent.usage: Usage`
- `ReplyEvent.may_pass: bool`

## class SandboxEnded

```python
from minicomb.errors import SandboxEnded

SandboxEnded(text: str, /)
```

A sandbox has ended. What failed in it may work in a new one, and asking this one again is of no use.

It is a kind of [`TransientError`](pipelines.md#class-transienterror).

## class SandboxSpec

```python
from minicomb.protocols import SandboxSpec

SandboxSpec(
    image: str | None = None,
    build: Path | None = None,
    cpus: float = 2,
    memory_mb: int = 4096,
    network: bool = True,
    reachable: tuple[str, ...] = (),
    env: Mapping[str, str] = {},
    setup: str = "",
    lifetime_s: float = 21600,
    saved: str | None = None,
    kept: str | None = None,
    privileged: bool = False,
)
```

The sandbox to create. Give `image`, a registry reference, or `build`, a local folder with a Dockerfile.

- `SandboxSpec.image: str | None`
- `SandboxSpec.build: Path | None`
- `SandboxSpec.cpus: float`
- `SandboxSpec.memory_mb: int`
- `SandboxSpec.network: bool`
- `SandboxSpec.reachable: tuple[str, ...]`: The only hosts that can be reached when `network` is False, over HTTPS. Agents need the services of their models. A provider that cannot do this raises [`SettingsError`](pipelines.md#class-settingserror), rather than open or close the whole network.
- `SandboxSpec.env: Mapping[str, str]`
- `SandboxSpec.setup: str`: A bash script to run on top of the image, as root and with a network. The provider keeps what comes of it for the next sandbox with the same image and script. The script does not get `env`.
- `SandboxSpec.lifetime_s: float`: The provider stops the sandbox after this long, even if minicomb has died.
- `SandboxSpec.saved: str | None`: What [`Sandbox.save`](plugins.md#sandboxsave) returned, to start with the folder that it saved. The provider may then keep the image, size and network of the sandbox that was saved. Raise [`SaveGone`](plugins.md#class-savegone) when there is no such save.
- `SandboxSpec.kept: str | None`: The folder that [`Sandbox.save`](plugins.md#sandboxsave) will be called with. Only the machine of an item has one, on which all its agents work. So there, root has to be able to do all that root may do on a Linux machine, such as mount file systems and make networks and control groups. A sandbox with only `saved` is to read the save, maybe while the machine that made it still runs.
- `SandboxSpec.privileged: bool`: Whether an agent in it is to have all rights on it, so that Docker works there. Only given to `check(...)`, which built-in providers have, before a run starts.

## class SaveGone

```python
from minicomb.errors import SaveGone

SaveGone(text: str, /)
```

There is no such save of a sandbox any more.

It is a kind of [`MinicombError`](pipelines.md#class-minicomberror).

## class ShellSandbox

```python
from minicomb.shell import ShellSandbox
```

[`exec`](plugins.md#shellsandboxexec), [`upload`](plugins.md#shellsandboxupload) and [`download`](plugins.md#shellsandboxdownload) of a [`Sandbox`](plugins.md#class-sandbox), for a class that has [`run`](plugins.md#shellsandboxrun).

### ShellSandbox.run

```python
async def run(
    self,
    script: str,
    given: BinaryIO,
    receive: Callable[[bytes], object],
    *,
    argument: str = "",
    cwd: str | None = None,
    env: Mapping[str, str] | None = None,
    timeout_s: float | None = None,
) -> tuple[int, bytes]: ...
```

Run `script` in bash with this argument, and with all of the file `given` as its input. Pass on its output, and return its exit code and standard error.

[`Sandbox.exec`](plugins.md#sandboxexec) says what holds for a time limit, a cancellation and processes in the background. If the sandbox has ended, raise [`SandboxEnded`](plugins.md#class-sandboxended), also if the platform reports it as an exit of the script.

### ShellSandbox.exec

```python
async def exec(
    self,
    command: str,
    *,
    cwd: str | None = None,
    env: Mapping[str, str] | None = None,
    stdin: str | None = None,
    timeout_s: float | None = None,
    on_output: Callable[[str], None] | None = None,
) -> ExecResult: ...
```

As [`Sandbox.exec`](plugins.md#sandboxexec), with [`run`](plugins.md#shellsandboxrun).

### ShellSandbox.upload

```python
async def upload(self, source: Path, target: str) -> None: ...
```

As [`Sandbox.upload`](plugins.md#sandboxupload), with [`run`](plugins.md#shellsandboxrun) and `tar`.

### ShellSandbox.download

```python
async def download(self, source: str, target: Path) -> None: ...
```

As [`Sandbox.download`](plugins.md#sandboxdownload), with [`run`](plugins.md#shellsandboxrun) and `tar`.

## class Usage

```python
from minicomb.protocols import Usage

Usage(
    input_tokens: int = 0,
    output_tokens: int = 0,
    cost_usd: float | None = None,
    is_estimate: bool = False,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    is_sum: bool = False,
)
```

What a reply, a completion or a trial spent.

- `usage.input_tokens: int`
- `usage.output_tokens: int`
- `usage.cost_usd: float | None`: None when nobody says what it cost, also when only a part of the cost is known. For an agent, LLM or decider that it runs itself, minicomb then works it out from the tokens and the public price, if there is one.
- `usage.is_estimate: bool`: Whether `cost_usd` may differ from what the service asks, because it comes from someone else's list of prices.
- `usage.cache_read_tokens: int`: How many of the `input_tokens` the service still knew from an earlier request. They cost much less.
- `usage.cache_write_tokens: int`: How many of the `input_tokens` it stored for a later request. For some models they cost more.
- `usage.is_sum: bool`: Whether it adds up several requests. Many models cost more for a long request, and a sum looks like one.

## usage_in

```python
from minicomb.protocols import usage_in

usage_in(answer: Mapping[str, Any]) -> Usage
```

What a service says that an answer of a model spent. `answer` is the JSON that has its `usage`, in the form of chat completions, Anthropic's Messages API, OpenAI's Responses API or decisions.

## WORKSPACE

```python
from minicomb.protocols import WORKSPACE
```

Where an agent's sandbox holds the workspace. It is the agent's working folder.

It is `'/workspace'`.
