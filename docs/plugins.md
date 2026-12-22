# Plug-ins

For anyone connecting minicomb to another service. There are four kinds, each a small class in [`protocols.py`](../src/minicomb/protocols.py), whose docstrings are the specification.

| Kind | Built in | What it does |
| --- | --- | --- |
| Sandbox provider | `docker`, `modal` | Creates sandboxes that run commands and copy folders. |
| Endpoint | `openai` | Answers completion requests. |
| Harness | `pi`, `claude-code`, `basic` | Lets a model work in a sandbox. |
| Trial runner | `harbor` | Runs and grades Harbor tasks. |

## Write your own

A plug-in is a class with the methods of its protocol. It has no base class and is registered nowhere. You name it in the settings as `module:Class`, and minicomb itself stays as it is. The module can be a file next to the pipeline's, or in any package that is installed beside minicomb.

This file is a whole harness. It gives the model one tool, which runs a bash script in the sandbox, and a reply that does not use it ends the turn:

```python
# my_plugins.py
from minicomb.protocols import WORKSPACE, CompletionRequest, Message, Tool, Turn, TurnEvent

RULES = f"You work on the files in {WORKSPACE}. Use the tool until everything is done, and only then reply without it."
PARAMETERS = {"type": "object", "properties": {"script": {"type": "string"}}, "required": ["script"]}
BASH = Tool("bash", f"Run a bash script in {WORKSPACE}, and get what it prints.", PARAMETERS)


class ScriptHarness:
    async def open(self, sandbox, agent, endpoint):
        return ScriptChat(sandbox, agent, endpoint)


class ScriptChat:
    def __init__(self, sandbox, agent, endpoint):
        self.sandbox, self.agent, self.endpoint = sandbox, agent, endpoint
        self.messages = [Message("system", RULES)]

    async def turn(self, message, *, on_event):
        before = len(self.messages)
        self.messages.append(Message("user", message))
        try:
            while True:
                request = CompletionRequest(self.agent.model, tuple(self.messages), (BASH,), options=self.agent.options)
                reply = await self.endpoint.complete(request, on_text=lambda text: on_event(TurnEvent("text", text)))
                on_event(TurnEvent("usage", usage=reply.usage))
                results = [await self.run(call, on_event) for call in reply.tool_calls]
                # Only now, because a chat with a call that has no result would be refused.
                if reply.text.strip() or results:  # Some services refuse a chat that has an empty message.
                    self.messages.append(Message("assistant", reply.text, reply.tool_calls, reasoning=reply.reasoning))
                self.messages += results
                if not results:
                    return Turn(reply.text)
        except Exception:  # Minicomb may send the turn again, so the chat forgets it.
            del self.messages[before:]
            raise

    async def run(self, call, on_event):
        script = call.arguments["script"]
        on_event(TurnEvent("tool", script))
        ended = await self.sandbox.exec(script, cwd=WORKSPACE, timeout_s=600)
        return Message("tool", f"{ended.stdout}{ended.stderr}\nexit code {ended.exit_code}", tool_call_id=call.id)

    async def close(self):
        pass
```

```toml
[agent.default]
harness = "my_plugins:ScriptHarness"
model = "your/model"
```

It leaves out what a harness needs in the long run. A tool call that is not valid fails the item, and a very long output fills up the chat. A reply that the output limit cut off counts as finished. When a turn is stopped during a command, the chat forgets the reply that asked for it.

If a chat also has the method `read_session`, the record keeps what it returns, so that you can see later how the agent worked. `KeepsSession` in `protocols.py` describes it. In the harness above, it would return `[asdict(message) for message in self.messages]`.

The other kinds work the same way:

| Kind | Where you name it | What minicomb calls it with |
| --- | --- | --- |
| Sandbox provider | `use` in `[sandbox.<name>]` | The table's `options`. |
| Endpoint | `use` in `[endpoint.<name>]` | `url`, `key` and the table's `options`. It has to keep `url` and `key` as attributes, because a harness may need them. |
| Harness | `harness` in `[agent.<name>]` | Nothing. Its `open` gets the agent's settings, and passes their `options` on to the model. |
| Trial runner | `use` in `[trials]` | The table's `options`. |

For example, `use = "my_plugins:Machines"` with `options = { size = "small" }` becomes `Machines(size="small")`, once in each run. Without a `url` in the settings, an endpoint gets an empty one, and without a `key_env`, its `key` is None.

`minicomb run --dry` finds a mistake in the name of a sandbox provider, but not in that of your own endpoint, harness or trial runner. That shows only when the first item needs it.

## Errors and retries

Raise `minicomb.TransientError` for a fault that may go away, and minicomb retries. Do not retry inside a plug-in, because the display could not show it. Minicomb retries creating a sandbox, copying folders, opening a harness, a turn, a completion and a trial run, but never a command in a sandbox.

The rule is about an operation that minicomb repeats itself. A turn of `claude-code` or `pi` is different: it is many requests that Claude Code or Pi makes, and minicomb can only repeat all of them. So these programs may send a failed request up to three more times before the turn fails, and the display does not show that.

## The built-in ones

A harness decides where the endpoint's key goes. `basic` and `pi` run on your machine, so the sandbox never holds it. `basic` cuts the middle out of a command's output when that is very long. `claude-code` runs in the sandbox and needs the key there, so its agent could read it. The variables that the agent's [`pass_env`](settings.md#keys-for-an-agent) names are in the sandbox with every harness, which need not do anything for that.

`claude-code` needs an endpoint that also answers Anthropic's Messages API, as Vercel AI Gateway and OpenRouter do. Amazon Bedrock has it at [an address of its own](settings.md#amazon-bedrock). It uses the `claude` that the image has on its `PATH`, so an image can fix the version. That has to be 2.1.321 or newer. An older one is refused, because it runs a program that the workspace's Git configuration names, and that program sees the key. Without a `claude` in the image, the newest one is installed.

To `claude-code`, the files in the workspace are only files, as they are to `basic`. It uses no settings, hooks, MCP servers, skills or `CLAUDE.md` from there, because a workspace may come from anywhere, and those could send the key away. Put what the agent should know in the pipeline's prompt. It ignores such files in the sandbox's home folder too, because an earlier agent may have written them. Only settings for the whole system, in `/etc/claude-code`, still count. Agents in one sandbox share all its files, so a reviewer that must be fully independent needs a sandbox of its own. If the workspace is a Git repository, Claude Code also tells the model its status and its latest commits.

`pi` runs [Pi](https://github.com/earendil-works/pi), an open-source agent program, with any model that the endpoint has. Its tools read, write and edit files and run commands, all in the sandbox. It is the default. It needs the `pi` command on your machine, version 1.7 or newer, and the [README](../README.md#a-first-run) says how to install it. Without it, a run does not start when any agent in the settings has this harness, also a solver. `pi` cuts the middle out of a command's output after 20 million characters, and its tools for reading and editing refuse a file of more than 10 MB. The model is told in both cases.

When the service says that a chat has become too long, Pi sums up the older part and goes on. For a model whose ID starts with `anthropic/`, it also marks what Anthropic should cache, which makes a long chat cheaper. Nothing that you set up for your own use of Pi counts, and no `AGENTS.md`, neither one on your machine nor one in the workspace.

`docker` runs containers with the `docker` command of your machine. Its images need bash. It builds a Dockerfile with a network, also for a sandbox that has none. An image that it built can stay on the disk when minicomb is killed. Images called `minicomb-*` are safe to remove while nothing runs.

`modal` runs sandboxes in your account at [Modal](https://modal.com). With `options = { runtime = "vm" }`, each one is a virtual machine with its own Linux kernel. An agent can then use Docker in it, for example to try a task that has a Compose file, which fails in Modal's default runtime. The image needs Docker, such as the packages `docker.io` and `docker-compose` of Debian 13 or newer, and nothing starts it by itself, so the agent runs `dockerd > /tmp/dockerd.log 2>&1 &` first. The time limit of a command does not stop the containers that it started.

`tests/live/test_sandbox.py` checks any sandbox provider against the protocol. Run it on yours first.
