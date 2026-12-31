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

You can also [write your own](custom.md) harness.

A pipeline does not know which harness its agents have. The prompt, the checks, and the problems that go back to the agent are the same with each.

## How it finds the model

The program in the harness writes the requests to the model by itself. Minicomb gives it the model's ID, and an address in the sandbox. From there, it passes each request on to the agent's [provider](../providers/README.md).

Pi and Claude Code each know some services: how to sign in, which models there are and what these can do.

| Provider | `pi` | `claude-code` |
| --- | --- | --- |
| [`vercel`](../providers/vercel.md) | Knows it | Calls its address, with Anthropic's Messages API |
| [`openrouter`](../providers/openrouter.md) | Knows it | Calls its address, with Anthropic's Messages API |
| [`bedrock`](../providers/bedrock.md) | Knows it | Knows it |
| A [`proxy`](../providers/proxy.md) | Calls its address, with the OpenAI-compatible chat completions API | Calls its address, with Anthropic's Messages API |

The requests are the program's own, so you cannot add a field to them, as an LLM's `options` can. What you can change is [Pi's settings](pi.md#settings) and [Claude Code's](claude-code.md#settings).

## Where it runs

Every harness is installed and runs in a sandbox, with any [sandbox provider](../sandboxes/README.md). You install nothing. Your machine only starts it and reads what it prints, so a small one can look after many agents.

The agents of an item share one sandbox, but each works in a [view](../../write/under-the-hood.md#what-happens-in-an-attempt) of its own. It finds neither the files nor the processes, ports, variables and temporary files of another.

The harnesses of all agents in your settings are installed when the first sandbox starts. The sandbox provider keeps the result for the next run. Each version of minicomb installs a fixed version of the program.

The image needs bash and glibc, and either `curl` or `apt-get`. The usual images of Debian, Ubuntu and Python have that. Alpine has no glibc.

## What an agent finds

Each session with an agent, and so each loop, has one view from its first reply to its last. In it are:

| What | How long it stays |
| --- | --- |
| The files that the agent [`sees`](../../write/pipelines.md#what-a-call-sees-and-writes), in `/workspace` | What it `writes` is kept after each reply. Another file that it changed is put back. One that it added stays for its next replies, and the workspace never gets it. |
| What the harness has to remember, in `/memory` | Until the end of the session. A reply that failed or took too long stays, as far as it got. |
| The keys that [`pass_env`](../../run/settings.md#keys-for-an-agent) names | Until the end of the session. |
| Everything else, such as programs that the agent installs | Until the end of the session. |

When a reply ends, minicomb ends every process that the agent left behind, so a server has to be started again in the next reply. Checks and commands never run in an agent's view, and find neither its keys nor what it installed.

A save of the machine holds the view of each open session, so [an agent can go on](../../run/record.md#sessions-that-go-on) after the machine is lost.

## The key

The provider's key stays outside of the agent's view. Minicomb adds it to each request on the way to the provider, so nothing in the sandbox can give it away. Only this agent and its commands can use this way, and only during a reply.

There are two exceptions. On [Amazon Bedrock](../providers/bedrock.md), the program signs in by itself and needs the key. And a key that [`pass_env`](../../run/settings.md#keys-for-an-agent) names is there because you want it to be.

An agent can still spend money with the provider. If the workspaces come from people you don't trust, use a key of its own for the run. With many services you can also give a key a budget.

## A sandbox without a network

An agent whose sandbox has `network = false` still reaches its model. That works with [`modal`](../sandboxes/modal.md) and [`sail`](../sandboxes/sail.md), and because all agents of an item share one machine, it also reaches the providers of the other agents in the settings, except those that only Harbor has, and their pages say what else is open. With [`docker`](../sandboxes/docker.md) it does not.

The model's provider has to be reachable from the sandbox. A service [at `localhost`](../providers/proxy.md#at-localhost) on your own machine is not.
