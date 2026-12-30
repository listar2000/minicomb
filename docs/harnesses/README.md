# Harnesses

A harness is the program that lets a model work in a sandbox. This page is for choosing one, and says what they all have in common. You name it in the settings of an agent:

```toml
[agent.default]
harness = "pi"
model = "vercel:your/model"
```

| | [`pi`](pi.md), the default | [`claude-code`](claude-code.md) |
| --- | --- | --- |
| Models | Any | Claude, or any that the provider offers through Anthropic's Messages API |
| Tokens and cost show up | After each request to the model | When a turn ends |
| It has its own prices | With `vercel` and `bedrock`, for each model in Pi's list | For Claude models |

Without a price of the harness, minicomb [estimates the cost](../providers/README.md#what-it-costs). You can also [write your own](custom.md) harness.

A pipeline does not know which harness its agents have. The prompt, the checks, and the problems that go back to the agent are the same with each.

## How it finds the model

The program in the harness calls the model by itself. Minicomb gives it the address and the key of the agent's [provider](../providers/README.md), and the model's ID.

Pi and Claude Code each know some services: how to sign in, which models there are, what these can do and what they cost.

| Provider | `pi` | `claude-code` |
| --- | --- | --- |
| [`vercel`](../providers/vercel.md) | Knows it | Calls its address, with Anthropic's Messages API |
| [`bedrock`](../providers/bedrock.md) | Knows it | Knows it |
| A [`proxy`](../providers/proxy.md) | Calls its address, with the OpenAI-compatible chat completions API | Calls its address, with Anthropic's Messages API |

The requests are the program's own, so you cannot add a field to them, as an LLM's `options` can. What you can change is [Pi's settings](pi.md#settings) and [Claude Code's](claude-code.md#settings).

## Where it runs

Every harness is installed and runs in a sandbox, with any [sandbox provider](../sandboxes/README.md). You install nothing. Your machine only starts it and reads what it prints, so a small one can look after many agents.

The agents of an item share one sandbox, the item's [machine](../glossary.md#machine). Each works there in a [view](../glossary.md#view) of its own, as if it were alone: it finds neither the files nor the processes, ports, variables and temporary files of another. They share only its processors and its memory. With a sandbox provider that cannot do this, such as Docker, each agent has a sandbox of its own.

The harnesses of all agents in your settings are installed before the first item starts. The sandbox provider keeps the result for the next run. Each version of minicomb installs a fixed version of the program.

The image needs bash and glibc, and either `curl` or `apt-get`. The usual images of Debian, Ubuntu and Python have that. Alpine has no glibc.

## What an agent finds

Each chat with an agent, and so each loop, has a view of its own from its first turn to its last. In it are:

| What | How long it stays |
| --- | --- |
| The files that the agent [`sees`](../pipelines.md#what-a-call-sees-and-writes), in `/workspace` | What it `writes` is kept after each turn. Another file that it changed is put back. One that it added stays for its next turns, and the workspace never gets it. |
| What the harness has to remember, in `/memory` | Until the end of the chat. A turn that failed is taken out again. A turn that took too long stays. |
| The provider's key, and the keys that [`pass_env`](../settings.md#keys-for-an-agent) names | Until the end of the chat. |
| Everything else, such as programs that the agent installs | Until the end of the chat. |

A turn has ended when the harness stops. Minicomb then ends every process that the agent left behind, so a server that it started has to be started again in the next turn.

Checks and commands never run in an agent's view, and find neither its keys nor what it installed.

## The key

The harness calls the model from the sandbox, so the provider's key is in the agent's view and the agent could read it. Minicomb keeps it out of the record, but not out of the agent's hands. If the workspaces come from people you don't trust, use a key of its own for the run. With many services you can also give a key a budget.

## A sandbox without a network

An agent whose sandbox has `network = false` still reaches its model over HTTPS, and nothing else. That works with [`modal`](../sandboxes/modal.md) and [`sail`](../sandboxes/sail.md). With [`docker`](../sandboxes/docker.md) it does not.

The model's provider has to be reachable from the sandbox. A service [at `localhost`](../providers/proxy.md#at-localhost) on your own machine is not.
