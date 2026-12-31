# Vercel AI Gateway

[Vercel AI Gateway](https://vercel.com/docs/ai-gateway) has models of many companies behind one address and one key. Minicomb's own live tests use it.

```sh
minicomb providers add vercel
```

```toml
[agent.default]
model = "vercel:anthropic/claude-haiku-5.5"
```

A model's ID has the company in front. [Vercel's list](https://vercel.com/ai-gateway/models) shows them all. The key is in the variable `AI_GATEWAY_API_KEY`.

It works with every built-in [harness](../harnesses/README.md).

Several companies may run the same model. The gateway chooses one for each session, which then [stays with it](README.md#one-company-for-each-session).

## A cache for Claude models

An LLM with a Claude model reads [nothing from a cache](README.md#one-company-for-each-session) unless its `options` ask for it:

```toml
[llm.editor]
model = "vercel:anthropic/claude-haiku-5.5"
options = { providerOptions = { gateway = { caching = "auto" } } }
```

This pays off from the second message of a session on. The first one costs a quarter more. In a try with 21,000 tokens, the next one cost a tenth.

## Cost

The cost of an LLM is what the gateway says about each request. The cost of an agent is what [its harness works out](../harnesses/README.md) from its own list of prices. In our tries with Pi and with Claude models in Claude Code, that was the same.
