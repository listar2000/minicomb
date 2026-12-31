# Providers

A provider is a service that has the models. You register it once on your machine, and after that a run only names it.

**Once per machine**, store the key. The command asks for it and does not show it:

```sh
minicomb providers add vercel
```

**In each run**, write the provider's name in front of a model in `minicomb.toml`. Each agent, LLM and [decider](../../write/deciders.md) can have its own:

```toml
[agent.default]
model = "vercel:openai/gpt-6.3-astra"

[agent.judge]
model = "vercel:google/gemini-4-neon"
```

What comes after the first colon is the model's ID, as the provider writes it. To try another one for a single run, add `--set agent.judge.model=vercel:anthropic/claude-haiku-5.5` to the command. If `judge` is an `LLM` in the pipeline and not an `Agent`, it is `llm.judge` in both places.

These are the kinds. All but the last are built in, so minicomb knows their address:

| Provider | | What it needs |
| --- | --- | --- |
| [`vercel`](vercel.md) | Vercel AI Gateway: models of many companies, with one key. | A key |
| [`openrouter`](openrouter.md) | OpenRouter: models of many companies, with one key. | A key |
| [`bedrock`](bedrock.md) | Amazon Bedrock: models in your AWS account. | A key, and a region if it is not `us-east-1` |
| `typesafe` | TypeSafe: decision models such as Jev, and only for [deciders](../../write/deciders.md). | A key |
| [`proxy`](proxy.md) | Any other address with an OpenAI-compatible API, such as a model on your own machine, or a proxy in front of your [subscription plans](plans.md). | A URL, and mostly a key |

For a service with an API of its own, you can [write a plug-in](custom.md).

## The providers of your machine

They are in `~/.minicomb/providers.toml`, and their keys in `~/.minicomb/.env`. `minicomb providers` shows them, and where the key of each one is:

```text
vercel       https://ai-gateway.vercel.sh/v1                             AI_GATEWAY_API_KEY is in ~/.minicomb/.env
openrouter   https://openrouter.ai/api/v1                                OPENROUTER_API_KEY is missing
bedrock      https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1   AWS_BEARER_TOKEN_BEDROCK is missing
proxy        https://plans.example.com/v1                                PROXY_KEY is in ~/.minicomb/.env
```

The built-in ones are always there. To add another one, choose any name and give its address:

```sh
minicomb providers add proxy --url https://plans.example.com/v1
```

The same command with only the name gives a provider another key. For anything else, edit the file. This is all that it can have:

```toml
[provider.proxy]
url = "https://plans.example.com/v1"
key_env = "PROXY_KEY"  # the variable with the key; leave it out if there is none

[provider.bedrock]
region = "eu-west-1"

[provider.lab]         # a second account at Vercel
use = "vercel"         # one of the kinds above; without it, the name says it, and any other name is a proxy
key_env = "LAB_KEY"
```

## On a machine without that file

On a server or in CI, the built-in providers need only their key in the environment. A run can also bring a provider in its own `minicomb.toml`, with the same `[provider.<name>]` table. That helps when others should run it without registering anything. [Settings](../../run/settings.md#what-overrides-what) says which table and which key counts.

## One company for each session

Behind Vercel AI Gateway and OpenRouter, several companies may run the same model, at different prices. Only the one that answered a session's last request has it in its cache, and there, what it has read before costs much less, though even the same company sometimes misses its cache. So the company that gives a session the first answer of a model gives all of them, also those to subagents. The service chooses it, unless you do, for all models of the table:

```toml
[agent.default]
model = "openrouter:z-ai/glm-5.3"
company = "wafer"  # as the service writes it on the page of the model
```

A session never goes to another company by itself. While its company is down, minicomb [tries again](../../run/settings.md) as with any service, and then the item fails. `minicomb resume` goes on with the same one, or with another if you name it, as in `minicomb resume NAME --set agent.default.company=OTHER`. The questions of an LLM that it asks again count as a new session.

Each request of an agent or an LLM also has the header `x-session-id`, which says to which session it belongs. A [proxy](proxy.md) gets it too, and can keep each session on one of your accounts.

Most models cache by themselves. Claude models cache only what a request marks. Pi marks it with the built-in providers, and Claude Code always does. An LLM does not, because most of its sessions are a single question, and marking costs more. If yours are long, turn it on in the LLM's `options`, in the way of [Vercel AI Gateway](vercel.md#a-cache-for-claude-models) or [OpenRouter](openrouter.md#a-cache-for-claude-models).

## What it costs

Minicomb shows what each item, agent and attempt cost. For agents, LLMs and deciders that it runs itself, it takes what the service says, and otherwise an estimate:

1. **The service.** Vercel AI Gateway and OpenRouter say with each answer what they charged for it, and so do some proxies. Minicomb reads that from each answer on its way to the agent, so it counts every request, also those of subagents and those that sum up a session, with any [harness](../harnesses/README.md).
2. **Public prices.** Minicomb takes the tokens, and the prices in [genai-prices](https://github.com/pydantic/genai-prices). What the service still had in its cache counts at its own, lower price if they list one.

For a [service](../../write/services.md#what-it-costs) such as [Harbor](../../write/harbor.md#cost), minicomb shows only what that says.

A `≈` in front of a cost means that it is an estimate, at least in part: what the tokens would cost through the API of the company that made the model. On a subscription plan, that is not what you pay. A company behind Vercel AI Gateway or OpenRouter may ask more or less: in our tries with models that are not Claude, from a sixth of the public price to one and a half times as much.

Without a public price there is no estimate, and the totals name the model. Minicomb never takes the price of a model with a similar name, such as that of `claude-opus-5.5` for its `-batch` or `-fast` variant.

Many models cost more for a very long request. Where minicomb knows only the sum of several requests, as with Claude Code on [Bedrock](bedrock.md), its estimate leaves that out.
