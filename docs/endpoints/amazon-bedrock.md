# Amazon Bedrock

[Amazon Bedrock](https://aws.amazon.com/bedrock/) runs models in your AWS account.

```toml
[endpoint.default]
url = "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1"
key_env = "AWS_BEARER_TOKEN_BEDROCK"

[agent.default]
provider = "amazon-bedrock"
model = "us.moonshotai.kimi-k3.1"

[llm.default]
model = "us.moonshotai.kimi-k3.1"
```

The key is an [Amazon Bedrock API key](https://docs.aws.amazon.com/bedrock/latest/userguide/api-keys.html). An AWS access key does not work. Your AWS account also has to be allowed to use the model.

[`provider`](../harnesses/README.md#the-service-that-has-the-model) is Pi's name for Bedrock. Claude Code calls it `bedrock`:

```toml
[agent.default]
harness = "claude-code"
provider = "bedrock"
model = "us.anthropic.claude-opus-5-5"
```

## Agents

With its `provider`, an agent needs only the key and the model's ID. Pi and Claude Code then use Bedrock's own API, and know what each model can do. So an agent can also use the Claude and GPT models, and minicomb shows what it cost.

They call Bedrock in `us-east-1`. For another region, name it here too:

```toml
[agent.default.env]
AWS_REGION = "eu-west-1"
```

If the agent's sandbox has [no network](../harnesses/README.md#a-sandbox-without-a-network), the `url` of its endpoint has to start with `https://bedrock-runtime.` and the same region, because that is the only host it can reach.

## The address of a model

An LLM, and an agent without a `provider`, use the `url`. It names the region, and it depends on the model. The page of each model in [AWS's list](https://docs.aws.amazon.com/bedrock/latest/userguide/model-cards.html) shows its endpoint and its ID under "Programmatic Access", and whether AWS is about to retire it:

| Models | `url` |
| --- | --- |
| New ones, such as Kimi K3.1, GLM 5.4 and GPT | `https://bedrock-runtime.<region>.amazonaws.com/openai/v1` |
| Older open ones, such as DeepSeek V3.2 and MiniMax M2.5 | `https://bedrock-mantle.<region>.api.aws/v1` |
| A few, such as Gemma 4 and Grok 4.3 | `https://bedrock-mantle.<region>.api.aws/openai/v1` |
| Claude | `https://bedrock-runtime.<region>.amazonaws.com/anthropic/v1` |

A new model has no ID for a single region. Use the one that starts with `global.`, or with `us.` if your region is in the US.

The older open models also answer at the first address. Do not use it for them: what they think is then part of their reply, so an LLM's reply is not the JSON that a rubric needs. To use models with different addresses in one run, give each address [its own endpoint table](README.md#more-than-one).

## What is different here

- **Cost.** Bedrock does not say what a request cost, so minicomb shows `$ ?` for an LLM. It does count the tokens. The cost of an agent comes from [the price list of its harness](../harnesses/README.md).
- **Long replies.** Many of the older models stop after 8,192 output tokens unless a request asks for more, for an LLM for example with `options = { max_tokens = 32000 }`.
- **gpt-oss.** These models often write a few words before the JSON that they are asked for. Choose another model for an LLM that judges.
- **Claude.** At the addresses above, Claude models have only Anthropic's Messages API, so an LLM cannot use them.
- **GPT.** For an LLM's JSON schemas, AWS describes GPT only without streaming, and minicomb always streams. So try a GPT model with your rubric before a long run.
- **Not tried yet.** We had no access to Claude, GPT and GLM 5.4 on Bedrock, so Claude Code has never had an answer from it. What this page says about them comes from the documentation. Pi with Kimi K3.1 works.
