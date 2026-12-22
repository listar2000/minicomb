# Plug-ins

For anyone connecting minicomb to another service. There are four kinds, each a small class in [`protocols.py`](../src/minicomb/protocols.py), whose docstrings are the specification.

| Kind | Built in | What it does |
| --- | --- | --- |
| Sandbox provider | `docker`, `modal` | Creates sandboxes that run commands and copy folders. |
| Endpoint | `openai` | Answers completion requests. |
| Harness | `basic`, `claude-code` | Lets a model work in a sandbox. |
| Trial runner | `harbor` | Runs and grades Harbor tasks. |

To use your own, name it in the settings:

```toml
[sandbox.default]
use = "my_package.machines:Provider"
options = { size = "small" }
```

Minicomb calls `Provider(size="small")` once in each run. An endpoint also gets `url` and `key`. A harness gets nothing here: it finds the agent's `options` in its settings, and passes them on to the model.

Raise `TransientError` for a fault that may go away, and minicomb retries. Do not retry inside a plug-in, because the display could not show it. Minicomb retries creating a sandbox, copying folders, opening a harness, a turn, a completion and a trial run, but never a command in a sandbox.

The rule is about an operation that minicomb repeats itself. A turn of `claude-code` is different: it is many requests that Claude Code makes, and minicomb can only repeat all of them. So Claude Code may send a failed request up to three more times before the turn fails, and the display does not show that.

A harness decides where the key goes. `basic` runs its loop on your machine, so the sandbox never holds a key. It cuts the middle out of a command's output when that is very long. `claude-code` runs in the sandbox and needs the key there, so its agent could read it.

`claude-code` needs an endpoint that also answers Anthropic's Messages API, as Vercel AI Gateway and OpenRouter do. It uses the `claude` that the image has on its `PATH`, so an image can fix the version. That has to be 2.1.321 or newer. An older one is refused, because it runs a program that the workspace's Git configuration names, and that program sees the key. Without a `claude` in the image, the newest one is installed.

To `claude-code`, the files in the workspace are only files, as they are to `basic`. It uses no settings, hooks, MCP servers, skills or `CLAUDE.md` from there, because a workspace may come from anywhere, and those could send the key away. Put what the agent should know in the pipeline's prompt. It ignores such files in the sandbox's home folder too, because an earlier agent may have written them. Only settings for the whole system, in `/etc/claude-code`, still count. Agents in one sandbox share all its files, so a reviewer that must be fully independent needs a sandbox of its own. If the workspace is a Git repository, Claude Code also tells the model its status and its latest commits.

`docker` runs containers with the `docker` command of your machine. Its images need bash. It builds a Dockerfile with a network, also for a sandbox that has none. An image that it built can stay on the disk when minicomb is killed. Images called `minicomb-*` are safe to remove while nothing runs.

`tests/live/test_sandbox.py` checks any sandbox provider against the protocol. Run it on yours first.
