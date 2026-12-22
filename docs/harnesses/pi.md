# Pi

The harness `pi` runs [Pi](https://github.com/earendil-works/pi), an open-source agent program that works with any model. It is the default.

```toml
[agent.default]
harness = "pi"
model = "your/model"
```

The [endpoint](../endpoints/README.md) needs an OpenAI-compatible chat completions API.

What it has in common with the other harnesses is on [their page](README.md).

## What the agent sees

Pi's tools read, write and edit files and run commands. The commands do not get the endpoint's key as a variable, so it does not show up in what `env` prints.

Pi uses no settings, extensions, skills or `AGENTS.md` from the workspace or the home folder, because a workspace may come from anywhere. Put what the agent should know in the pipeline's prompt.

When the service says that a chat has become too long, Pi sums up the older part and goes on. For a model whose ID starts with `anthropic/`, it also marks what Anthropic should cache, which makes a long chat cheaper.

## Limits

- A command is stopped after 10 minutes, unless the agent gives another limit.
- Pi may send a failed request up to three more times before the turn fails. The display does not show that.
