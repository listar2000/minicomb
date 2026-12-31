# Amazon Bedrock

[Amazon Bedrock](https://aws.amazon.com/bedrock/) runs models in your AWS account.

```sh
minicomb providers add bedrock --region us-east-1
```

```toml
[agent.default]
model = "bedrock:us.moonshotai.kimi-k3.1"
```

The key is an [Amazon Bedrock API key](https://docs.aws.amazon.com/bedrock/latest/userguide/api-keys.html), in the variable `AWS_BEARER_TOKEN_BEDROCK`. An AWS access key does not work. Your AWS account also has to be allowed to use the model.

Without `--region`, the region is `us-east-1`. For models in two regions, register a second provider, such as `minicomb providers add bedrock-eu --use bedrock --region eu-west-1`.

A new model has no ID for a single region. Use the one that starts with `global.`, or with `us.` if your region is in the US. The page of each model in [AWS's list](https://docs.aws.amazon.com/bedrock/latest/userguide/model-cards.html) shows its ID under "Programmatic Access", and whether AWS is about to retire it.

## Agents

Pi and Claude Code know Bedrock and use its own API, so they know what each model can do. An agent can also use the Claude and GPT models, and minicomb shows what it cost.

## LLMs

An LLM uses the OpenAI-compatible API at `https://bedrock-runtime.<region>.amazonaws.com/openai/v1`, which has the newer models, such as Kimi K3.1, GLM 5.4 and GPT. Some models are at another address of Bedrock. Register each one that you need as a [proxy](proxy.md) with a name of its own:

| Models | `url` |
| --- | --- |
| Older open ones, such as DeepSeek V3.2 and MiniMax M2.5 | `https://bedrock-mantle.<region>.api.aws/v1` |
| A few, such as Gemma 4 and Grok 4.3 | `https://bedrock-mantle.<region>.api.aws/openai/v1` |

```toml
[provider.mantle]
url = "https://bedrock-mantle.us-east-1.api.aws/v1"
key_env = "AWS_BEARER_TOKEN_BEDROCK"
```

The older open models also answer at the first address. Do not use it for them: what they think is then part of their reply, so an LLM's reply is not the JSON that a rubric needs.

## What is different here

- **Key.** Pi and Claude Code sign in at Bedrock by themselves. So the agent's sandbox has the key, unlike [that of other providers](../harnesses/README.md#the-key).
- **Cost.** Bedrock does not say what a request cost, so the cost is [an estimate](README.md#what-it-costs) from Amazon's prices.
- **Long messages.** Many of the older models stop after 8,192 output tokens unless a request asks for more, for an LLM for example with `options = { max_tokens = 32000 }`.
- **gpt-oss.** These models often write a few words before the JSON that they are asked for. Choose another model for an LLM that judges.
- **Claude.** On Bedrock, Claude models have no OpenAI-compatible API, so an LLM cannot use them.
- **GPT.** For an LLM's JSON schemas, AWS describes GPT only without streaming, and minicomb always streams. So try a GPT model with your rubric before a long run.
- **Not tried yet.** We had no access to Claude, GPT and GLM 5.4 on Bedrock, so Claude Code has never had an answer from it. What this page says about them comes from the documentation. Pi with Kimi K3.1 works.
