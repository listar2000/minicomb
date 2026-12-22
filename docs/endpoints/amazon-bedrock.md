# Amazon Bedrock

[Amazon Bedrock](https://aws.amazon.com/bedrock/) runs models in your AWS account.

```toml
[endpoint.default]
url = "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1"
key_env = "AWS_BEARER_TOKEN_BEDROCK"

[agent.default]
model = "us.moonshotai.kimi-k3.1"

[llm.default]
model = "us.moonshotai.kimi-k3.1"
```

The key is an [Amazon Bedrock API key](https://docs.aws.amazon.com/bedrock/latest/userguide/api-keys.html). An AWS access key does not work. Your AWS account also has to be allowed to use the model.

## The address of a model

The address names the region, and it depends on the model. The page of each model in [AWS's list](https://docs.aws.amazon.com/bedrock/latest/userguide/model-cards.html) shows its endpoint and its ID under "Programmatic Access", and whether AWS is about to retire it:

| Models | `url` |
| --- | --- |
| New ones, such as Kimi K3.1, GLM 5.4 and GPT | `https://bedrock-runtime.<region>.amazonaws.com/openai/v1` |
| Older open ones, such as DeepSeek V3.2 and MiniMax M2.5 | `https://bedrock-mantle.<region>.api.aws/v1` |
| A few, such as Gemma 4 and Grok 4.3 | `https://bedrock-mantle.<region>.api.aws/openai/v1` |
| Claude | `https://bedrock-runtime.<region>.amazonaws.com/anthropic/v1` |

A new model has no ID for a single region. Use the one that starts with `global.`, or with `us.` if your region is in the US.

The older open models also answer at the first address. Do not use it for them: what they think is then part of their reply, so an LLM's reply is not the JSON that a rubric needs. To use models with different addresses in one run, give each address [its own endpoint table](README.md#more-than-one).

## What is different here

- **Cost.** Bedrock does not say what a request cost, so minicomb shows `$ ?`. It does count the tokens.
- **Long replies.** Many of the older models stop after 8,192 output tokens unless a request asks for more, for example with `options = { max_tokens = 32000 }`.
- **gpt-oss.** These models often write a few words before the JSON that they are asked for. Choose another model for an LLM that judges.
- **Claude.** On Bedrock, Claude models have only Anthropic's Messages API, so only the harness [`claude-code`](../harnesses/claude-code.md) can use them.
- **GPT.** For an agent, the limit that [the page on endpoints](README.md#gpt-models) describes should hold here too: recent models only with reasoning off, and some not at all. An LLM needs no tools, but for JSON schemas, AWS describes GPT only without streaming, and minicomb always streams. So try a GPT model with your rubric before a long run.
- **Not tried yet.** We had no access to Claude, GPT and GLM 5.4 on Bedrock. What this page says about them comes from the documentation.
