# Vercel AI Gateway

[Vercel AI Gateway](https://vercel.com/docs/ai-gateway) has models of many companies behind one address and one key. Minicomb's own live tests use it.

```toml
[endpoint.default]
url = "https://ai-gateway.vercel.sh/v1"
key_env = "AI_GATEWAY_API_KEY"

[agent.default]
model = "anthropic/claude-haiku-5.5"
```

A model's ID has the company in front. [Vercel's list](https://vercel.com/ai-gateway/models) shows them all.

It works with every built-in [harness](../harnesses/README.md), because it also answers Anthropic's Messages API at this address. It says what each request cost, so minicomb can show the cost of a run.
