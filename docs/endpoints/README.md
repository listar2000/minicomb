# Endpoints

An endpoint is a service that runs models. This page is for connecting one. You give its address, and the name of the environment variable that holds [its key](../settings.md#keys):

```toml
[endpoint.default]
url = "https://ai-gateway.vercel.sh/v1"
key_env = "AI_GATEWAY_API_KEY"
```

| Service | |
| --- | --- |
| [Vercel AI Gateway](vercel-ai-gateway.md) | Models of many companies, with one key. |
| [Amazon Bedrock](amazon-bedrock.md) | Models in your AWS account. |
| [Another OpenAI-compatible service](#another-openai-compatible-service) | Needs only its address and key. |
| [Your own endpoint](custom.md) | For a service with another API. |

## Another OpenAI-compatible service

Minicomb works with any service that has an OpenAI-compatible chat completions API. Its `url` is the address without `/chat/completions` at the end. For OpenRouter, for example:

```toml
[endpoint.default]
url = "https://openrouter.ai/api/v1"
key_env = "OPENROUTER_API_KEY"
```

If the service does not say what a request cost, minicomb shows `$ ?`. For an agent there, leave out `provider`. Its cost is then unknown too, whatever the service says.

### GPT models

From GPT-5.4 on, [OpenAI's chat completions](https://developers.openai.com/api/docs/guides/migrate-to-responses) take tools only when reasoning is off. An agent needs tools, and without a [`provider`](../harnesses/README.md#the-service-that-has-the-model), the harness `pi` uses chat completions. So we expect that such an agent cannot use these models at OpenAI itself, or at a service that passes this limit on.

With a provider, Pi chooses an API that has no such limit. `openai/gpt-6.3-astra` works with `provider = "vercel-ai-gateway"`. At OpenAI itself, `provider = "openai"` should help, with the key in `OPENAI_API_KEY`, but we have not tried that. An LLM uses no tools, so the limit does not concern it.

## More than one

Each agent and each LLM can name its own endpoint. An agent calls it from its [sandbox](../harnesses/README.md), so a service at `localhost` on your machine works only for an LLM:

```toml
[endpoint.local]
url = "http://localhost:8000/v1"

[llm.judge]
model = "your/model"
endpoint = "local"
```
