# Vercel AI Gateway

[Vercel AI Gateway](https://vercel.com/docs/ai-gateway) has models of many companies behind one address and one key. Minicomb's own live tests use it.

```toml
[endpoint.default]
url = "https://ai-gateway.vercel.sh/v1"
key_env = "AI_GATEWAY_API_KEY"

[agent.default]
provider = "vercel-ai-gateway"
model = "anthropic/claude-haiku-5.5"
```

A model's ID has the company in front. [Vercel's list](https://vercel.com/ai-gateway/models) shows them all.

It works with every built-in [harness](../harnesses/README.md). `provider` is Pi's name for it. For `claude-code`, leave `provider` out, because the gateway also answers Anthropic's Messages API at this address.

The cost of an LLM is what the gateway says about each request. The cost of an agent is what [its harness works out](../harnesses/README.md) from its own list of prices. In our tries with Pi and with Claude models in Claude Code, that was the same.
