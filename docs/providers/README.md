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

There are three kinds:

| Provider | | What it needs |
| --- | --- | --- |
| [`vercel`](vercel.md) | Vercel AI Gateway: models of many companies, with one key. | A key |
| [`bedrock`](bedrock.md) | Amazon Bedrock: models in your AWS account. | A key, and a region if it is not `us-east-1` |
| [`proxy`](proxy.md) | Any other address with an OpenAI-compatible API, such as a proxy in front of your subscription plans, OpenRouter, or a model on your own machine. | A URL, and mostly a key |

For a service with an API of its own, you can [write a plug-in](custom.md).

## Who uses which

Each agent and each LLM has its own model, so each can have its own provider:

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
vercel    https://ai-gateway.vercel.sh/v1                             AI_GATEWAY_API_KEY is in ~/.minicomb/.env
bedrock   https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1   AWS_BEARER_TOKEN_BEDROCK is missing
proxy     https://plans.example.com/v1                                PROXY_KEY is in ~/.minicomb/.env
```

`vercel` and `bedrock` are always there. To add another one, choose any name and give its address:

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
use = "vercel"         # vercel, bedrock or proxy; without it, the name says it, and any other name is a proxy
key_env = "LAB_KEY"
```

## On a machine without that file

On a server or in CI, `vercel` and `bedrock` need only their key in the environment. A run can also bring a provider in its own `minicomb.toml`, with the same `[provider.<name>]` table. That helps when others should run it without registering anything. The run then uses this table and nothing of one with the same name on the machine, so an address never gets the key of another.

[Settings](../settings.md#what-overrides-what) says in which order minicomb looks.
