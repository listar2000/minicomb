# Write your own harness

For anyone who wants agents to work with another program, or with a loop of their own. A harness is a class with one method, `open`. It returns a chat with two methods, `turn` and `close`. The docstrings of `Harness` and `HarnessChat` in [`protocols.py`](../../src/minicomb/protocols.py) are the specification.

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

[Plug-ins](../plugins.md#use-your-own) says where minicomb looks for the file.

It leaves out what a harness needs in the long run. A tool call that is not valid fails the item, and a very long output fills up the chat. A reply that the output limit cut off counts as finished. When a turn is stopped during a command, the chat forgets the reply that asked for it.

If a chat also has the method `read_session`, the record keeps what it returns, so that you can see later how the agent worked. `KeepsSession` in `protocols.py` describes it. In the harness above, it would return `[asdict(message) for message in self.messages]`.

## What minicomb does for you

It creates the sandbox, puts the workspace in `/workspace` before each turn, and copies the files back after it. It runs the checks, and sends the problems as the next message. A very long list of them is in the folder `/problems`, and what the pipeline passes as `reading` is in `/reading`, so let the agent read files outside its working folder. The variables that [`pass_env`](../settings.md#keys-for-an-agent) names are in the sandbox already.

## Run an existing program

Most harnesses connect a program that has its own loop, as [`pi`](pi.md) and [`claude-code`](claude-code.md) do. Such a program does not use `endpoint.complete`. It sends its own requests to `endpoint.url`, with `endpoint.key`. If it runs in the sandbox, pass the key in `env` or `stdin`, never in the command.

Make sure that the program does not follow settings or instructions that it finds in the workspace. A workspace may come from anywhere, and those could send the key away.
