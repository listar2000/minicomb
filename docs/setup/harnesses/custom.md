# Write your own harness

For anyone who wants agents to work with another program. A harness only describes that program: how to install it, how to run it for one reply, and how to read what it prints. Minicomb does everything else. The reference of [`Harness`](../../api/plugins.md#class-harness) and [`ReplyEvent`](../../api/plugins.md#class-replyevent) has every rule.

This file is a whole harness. It runs [mini-swe-agent](https://mini-swe-agent.com):

```python
# my_plugins.py
import json

from minicomb.protocols import ReplyEvent, Usage


class MiniSweAgent:
    install = "pip install mini-swe-agent==3.1.0"

    run = """
        export OPENAI_BASE_URL=$MODEL_URL OPENAI_API_KEY=$MODEL_KEY MSWEA_CONFIGURED=1 MSWEA_COST_TRACKING=ignore_errors
        { cat; echo; } >> "$MEMORY/messages"  # It cannot go on with a session, so it gets all messages again.
        echo "{model: {context_window: 200000, model_kwargs: {extra_body: $MODEL_OPTIONS}}}" > "$MEMORY/options.yaml"
        mini --yolo --exit-immediately --cost-limit 0 --model "openai/$MODEL" --config mini.yaml \
            --config "$MEMORY/options.yaml" --task "$(cat "$MEMORY/messages")" --output "$MEMORY/run.json" >&2
        python3 -m json.tool --no-indent "$MEMORY/run.json" | tee "$MEMORY/session.jsonl"
    """

    session = "session.jsonl"

    async def read(self, output):
        said = ""
        async for line in output:
            *messages, end = json.loads(line)["messages"]
            for message in messages:
                if message["role"] == "assistant":
                    spent = message["extra"]["response"]["usage"]
                    cached = (spent.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
                    usage = Usage(
                        spent["prompt_tokens"], spent["completion_tokens"], spent.get("cost"), cache_read_tokens=cached
                    )
                    yield ReplyEvent("usage", usage=usage)
                    said = message["content"] or ""
                    yield ReplyEvent("text", said)
            if end["extra"]["exit_status"] == "Submitted":
                yield ReplyEvent("done", said)
            else:
                yield ReplyEvent("failed", end["content"])
```

```toml
[agent.default]
harness = "my_plugins:MiniSweAgent"
model = "vercel:your/model"
```

[Plug-ins](../README.md#use-your-own) says where minicomb looks for the file. The image of the sandbox needs what your scripts use besides `bash` and `curl`, which is Python here.

It leaves out what a harness needs in the long run. It assumes that the model can take 200,000 tokens. A failure never counts as one that may pass, so an overloaded service fails the item. The session remembers only the messages, not what the agent did after them, so an agent whose reply broke off has only the files to go on from. And mini-swe-agent does not save what it did when it is interrupted.

## What minicomb does for you

- **The program.** It installs it once for each image, starts `run` for each reply, and stops it when the reply takes too long. When a reply ends, no process of it stays.
- **The session.** It keeps `$MEMORY` until the session ends. When a reply breaks off, it sends the message again and says why, and that the agent should look at the files first.
- **The files.** What the agent `sees` is in `/workspace`, and minicomb keeps what it `writes` after each reply. It runs the checks, and sends the problems as the next message. What the pipeline passes as `reading` is in `/reading`, and so is a very long list of problems, so let the agent read files outside its working folder.
- **Other agents.** Several may work in one sandbox at once, but none finds anything of another. So your scripts may use any port or folder.
- **The settings.** `run` finds the agent's model and `options`, and the address and key of its provider, in variables.
- **The keys.** The variables that [`pass_env`](../../run/settings.md#keys-for-an-agent) names are in the sandbox already. Keys are replaced in what `read` gives, in errors and in the session.
- **The network.** The host of `$MODEL_URL` can be reached even when the sandbox has [no other network](README.md#a-sandbox-without-a-network).

## What to look out for

- **The cost.** Give what the service says, which [`cost_in`](../../api/plugins.md#cost_in) finds in an answer, or None. Do not give what the program works out from its own prices. Without a cost, minicomb [estimates it](../providers/README.md#what-it-costs) from the tokens, so fill in [`Usage`](../../api/plugins.md#class-usage) with care: tokens from the cache cost less, and a sum of several requests looks like a long one.
- **The session's ID.** Let the program send the header `x-session-id` with each request, with an ID that stays the same until the end of the session and that no other session has. A service with several companies behind it then [keeps the session on one](../providers/README.md#one-company-for-each-session). Without it, the next request may go to one that does not have the session in its cache, and cost much more. If the program does not know the header but takes others, make an ID in the first reply and keep it in `$MEMORY`.
- **Files that configure the program.** A workspace may come from anywhere. Settings, hooks or instructions that the program finds there could send the key away, so turn all of that off.
- **Output word by word.** Let the program print whole messages, or drop the rest in the sandbox with `grep`. With a few hundred agents at once, each word that reaches minicomb keeps your machine busy.
- **Requests for permission.** Nobody is there to answer.

## Test it

Minicomb's own tests for harnesses can check yours. They run your program in a sandbox, where a script takes the place of the model, so on Docker they need no key and cost nothing. Get the [repository](https://github.com/listar2000/minicomb), and run them with the folder of your file on Python's path:

```sh
PYTHONPATH=/folder/of/your/file MINICOMB_LIVE_HARNESS=my_plugins:MyHarness \
    uv run --all-extras pytest tests/live/test_harness.py -k "my_plugins and docker"
```

They check that:

- a reply reports each step and its tokens, and no cost that is wrong
- instructions in the workspace, such as `AGENTS.md`, do not reach the model; add the files that only your program reads to `CONFIGURING` in that test file
- the session remembers a reply that failed or was stopped, as far as it got
- each request says in the header `x-session-id` to which session it belongs
- a service that is down counts as a failure that may pass, after at most nine tries

To your harness, the model is behind a [proxy](../providers/proxy.md). The script speaks the chat completions API and Anthropic's Messages API, always as a stream. It expects:

- a tool called `bash` or `shell` that takes a `command`
- a program that ends its reply at a message without a tool call, and asks the model for nothing else, such as a title for the session
- a session that has the messages too

mini-swe-agent ends its reply with a command instead, so these tests do not fit the harness above.
