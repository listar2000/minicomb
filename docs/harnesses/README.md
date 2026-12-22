# Harnesses

A harness is the program that lets a model work in a sandbox. This page is for choosing one, and says what they all have in common. You name it in the settings of an agent:

```toml
[agent.default]
harness = "pi"
model = "your/model"
```

| | [`pi`](pi.md), the default | [`claude-code`](claude-code.md) |
| --- | --- | --- |
| Models | Any that the endpoint has, with [a limit for GPT](../endpoints/README.md#gpt-models) | Those that the endpoint offers through Anthropic's Messages API |
| Tokens and cost show up | After each request to the model | When a turn ends |

You can also [write your own](custom.md).

A pipeline does not know which harness its agents have. The prompt, the checks, and the problems that go back to the agent are the same with each.

## Where it runs

Every harness is installed and runs in the agent's own sandbox, with any [sandbox provider](../sandboxes/README.md). You install nothing. Your machine only starts it, reads what it prints, and copies the files, so a small one can look after many agents.

The first agent with a new image waits until the harness is installed. The provider keeps the result for the next ones. Each version of minicomb installs a fixed version of the program.

The image needs bash and glibc, and either `curl` or `apt-get`. The usual images of Debian, Ubuntu and Python have that. Alpine has no glibc.

## What is in the sandbox

| What | How long it stays |
| --- | --- |
| The files of the workspace, in `/workspace` | Minicomb brings them up to date before each turn, and copies them back after it. |
| What the harness has to remember, in `/memory` | Until the end of the chat. A turn that failed is taken out again. A turn that took too long stays. |
| The endpoint's key, and the keys that [`pass_env`](../settings.md#keys-for-an-agent) names | Until the end of the chat. |
| Everything else, such as programs that the agent installs | Until the end of the chat. |

Each chat with an agent, and so each loop, has a sandbox of its own. Checks and steps never run in it, and their sandboxes have no key.

## The key

The harness calls the model from the sandbox, so the endpoint's key is there and the agent could read it. Minicomb keeps it out of the record, but not out of the agent's hands. If the workspaces come from people you don't trust, use a key of its own for the run. With many services you can also give a key a budget.

## A sandbox without a network

An agent whose sandbox has `network = false` still reaches its model over HTTPS, and nothing else. That works with [`modal`](../sandboxes/modal.md) and [`sail`](../sandboxes/sail.md). With [`docker`](../sandboxes/docker.md) it does not, so an item fails as soon as it needs such an agent.

The model's service has to be reachable from the sandbox. A service at `localhost` on your own machine is not.
