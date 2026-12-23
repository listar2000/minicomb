# Harnesses

A harness is the program that lets a model work in a sandbox. This page is for choosing one, and says what they all have in common. You name it in the settings of an agent:

```toml
[agent.default]
harness = "pi"
model = "your/model"
```

| | [`pi`](pi.md), the default | [`claude-code`](claude-code.md) |
| --- | --- | --- |
| Models | Any | Claude, or any that the endpoint offers through Anthropic's Messages API |
| Tokens and cost show up | After each request to the model | When a turn ends |
| The cost is known | With a `provider`, for each model in Pi's list | For Claude models |

You can also [write your own](custom.md).

A pipeline does not know which harness its agents have. The prompt, the checks, and the problems that go back to the agent are the same with each.

## The service that has the model

The program in the harness calls the model by itself. Pi and Claude Code each know some services: how to sign in, which models there are, what these can do and what they cost. `provider` is the program's own name for such a service. The key and the address stay in the [endpoint](../endpoints/README.md):

```toml
[endpoint.default]
url = "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1"
key_env = "AWS_BEARER_TOKEN_BEDROCK"

[agent.default]
harness = "pi"
provider = "amazon-bedrock"
model = "us.moonshotai.kimi-k3.1"
```

| Service | `provider` in `pi` | `provider` in `claude-code` |
| --- | --- | --- |
| [Vercel AI Gateway](../endpoints/vercel-ai-gateway.md) | `vercel-ai-gateway` | None |
| [Amazon Bedrock](../endpoints/amazon-bedrock.md) | `amazon-bedrock` | `bedrock` |
| Another one | None | None |

Without a `provider`, the program gets only the endpoint's address, its key and the model's ID. Pi then calls it as an OpenAI-compatible chat completions API, and Claude Code as Anthropic's Messages API. Neither program knows what the model can do or what it costs there.

The programs know more services than these. Another name that needs only one key may work, but we have not tried any. A wrong name shows only when the first agent starts.

The requests are the program's own, so you cannot add a field to them, as an LLM's `options` can. What you can change is [Pi's settings](pi.md#settings) and [Claude Code's](claude-code.md#settings).

With a `provider`, the program finds the address by itself. It gets the key in the variable that `key_env` names, so use the name that the program looks for. `url` then still says what [a sandbox without a network](#a-sandbox-without-a-network) can reach, and where an LLM finds its model. What else the program needs to know goes into `env`, such as a region:

```toml
[agent.default.env]
AWS_REGION = "eu-west-1"
```

These variables are in the agent's sandbox, and the record shows them, so never put a key there. For a key, there is [`pass_env`](../settings.md#keys-for-an-agent).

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
