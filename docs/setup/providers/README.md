# Providers

A provider is a service that has the models. You register it once on your machine, and after that a run only names it.

**Once per machine**, store the key. The command asks for it and does not show it:

```sh
minicomb providers add vercel
```

**In each run**, write the provider's name in front of a model in `minicomb.toml`:

```toml
[agent.default]
model = "vercel:openai/gpt-6.3-astra"
```

These are the kinds. All but the last are built in, so minicomb knows their address:

| Provider | | What it needs |
| --- | --- | --- |
| [`vercel`](vercel.md) | Vercel AI Gateway: models of many companies, with one key. | A key |
| [`openrouter`](openrouter.md) | OpenRouter: models of many companies, with one key. | A key |
| [`bedrock`](bedrock.md) | Amazon Bedrock: models in your AWS account. | A key, and a region if it is not `us-east-1` |
| `typesafe` | TypeSafe: decision models such as Jev, and only for [deciders](../../write/deciders.md). | A key |
| [`proxy`](proxy.md) | Any other address with an OpenAI-compatible API, such as a model on your own machine, or a proxy in front of your [subscription plans](plans.md). | A URL, and mostly a key |

For a service with an API of its own, you can [write a plug-in](custom.md).

## Who uses which

Each agent, LLM and [decider](../../write/deciders.md) has its own model, so each can have its own provider:

```toml
[agent.default]
model = "vercel:openai/gpt-6.3-astra"

[agent.judge]
model = "proxy:gemini-4-neon"

[llm.editor]
model = "bedrock:us.moonshotai.kimi-k3.1"
```

What comes after the first colon is the model's ID, as the provider writes it. To try another one for a single run, add `--set agent.judge.model=vercel:google/gemini-4-neon` to the command.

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

On a server or in CI, the built-in providers need only their key in the environment. A run can also bring a provider in its own `minicomb.toml`, with the same `[provider.<name>]` table. That helps when others should run it without registering anything. The run then uses this table and nothing of one with the same name on the machine, so an address never gets the key of another.

[Settings](../../run/settings.md#what-overrides-what) says in which order minicomb looks.

## One company for each session

Behind Vercel AI Gateway and OpenRouter, several companies may run the same model. Only the one that answered a session's last request has it in its cache, and there, what it has read before costs much less. So you name no company, and a session still stays with the one that it began with. If that one fails, the service takes another. Even the same company sometimes misses its cache. The questions of an LLM that `minicomb resume` asks again count as a new session.

For this, minicomb adds a header to each request of an agent or an LLM that says to which session it belongs. A [proxy](proxy.md) gets it too, and can keep each session on one of your accounts.

Most models cache by themselves. Claude models cache only what a request marks. Pi marks it with the built-in providers, and Claude Code always does. An LLM does not, because most of its sessions are a single question, and marking costs more. If yours are long, turn it on in the LLM's `options`, in the way of [Vercel AI Gateway](vercel.md#a-cache-for-claude-models) or [OpenRouter](openrouter.md#a-cache-for-claude-models).

## When a provider stops answering

A plan can be used up in the middle of a run, a key can be withdrawn, or a service can be down for longer than the [retries](../../run/settings.md) take. Each further item would then only fail in the same way. So after three items in a row that failed for the same reason, no more start. Those that run go on as far as they can, and then the run ends with that reason:

```text
No more items start, because several in a row failed like this: https://plans.example.com/v1: HTTP 429, come back in
1:57:32: The usage limit has been reached (trips.py:31, in draft)
380 items are left.
```

`minicomb resume` goes on later: first with the items that are left, and then with those that failed. Minicomb does not wait for a plan by itself, because that can take days. A pipeline that catches the error and asks another model is not affected.

Minicomb looks only at the reason, so a mistake in your pipeline that fails every item also ends the run early.

## What it costs

Minicomb shows what each item, agent and attempt cost. For agents, LLMs and deciders that it runs itself, it takes what the service says, and otherwise an estimate:

1. **The service.** Vercel AI Gateway and OpenRouter say with each answer what they charged for it, and so do some proxies. Minicomb reads that from each answer on its way to the agent, so it counts every request, also those of subagents and those that sum up a session, with any [harness](../harnesses/README.md).
2. **Public prices.** Minicomb takes the tokens, and the prices in [genai-prices](https://github.com/pydantic/genai-prices). What the service still had in its cache counts at its own, lower price if they list one.

For a [service](../../write/services.md#what-it-costs) such as [Harbor](../../write/harbor.md#cost), minicomb shows only what that says.

A `≈` in front of a cost means that it is an estimate, at least in part: what the tokens would cost through the API of the company that made the model. On a subscription plan, that is not what you pay. A company behind Vercel AI Gateway or OpenRouter may ask more or less: in our tries with models that are not Claude, from a sixth of the public price to one and a half times as much.

Without a public price there is no estimate, and the totals name the model. Minicomb never takes the price of a model with a similar name, such as that of `claude-opus-5.5` for its `-batch` or `-fast` variant.

Many models cost more for a very long request. Where minicomb knows only the sum of several requests, as with Claude Code on [Bedrock](bedrock.md), its estimate leaves that out.
