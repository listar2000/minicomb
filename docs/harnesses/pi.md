# Pi

The harness `pi` runs [Pi](https://github.com/earendil-works/pi) in the sandbox. Pi is an open-source agent program that works with any model. It is the default.

```toml
[agent.default]
harness = "pi"
model = "your/model"
```

## What it needs

- **An endpoint with an OpenAI-compatible chat completions API.** The [endpoints](../endpoints/README.md) say which have one.
- **An image with glibc,** as Debian and Ubuntu have it. Pi does not run on Alpine. You need not install anything, because minicomb adds Pi 1.11.0 to the image.

## The key

The endpoint's key is in the sandbox while the agent works, so the agent could read it. Use a key that can do little harm, such as one with a spending limit. The agent's commands do not get it as a variable, so it does not show up in what `env` prints.

## How it works

Pi's tools read, write and edit files and run commands. When a chat has become too long for the service, Pi sums up the older part and goes on. For a model whose ID starts with `anthropic/`, it also marks what Anthropic should cache, which makes a long chat cheaper.

Pi uses no settings, extensions, skills or `AGENTS.md` from the workspace or the home folder, because a workspace may come from anywhere. Put what the agent should know in the pipeline's prompt.

## Limits

- A command has no time limit unless the agent gives it one. Pi's prompt says so, but one that hangs can still take the rest of the turn, up to [`turn_timeout_s`](../settings.md).
- Pi may send a failed request up to three more times before the turn fails. The display does not show that.
