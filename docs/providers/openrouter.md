# OpenRouter

[OpenRouter](https://openrouter.ai) has models of many companies behind one address and one key.

```sh
minicomb providers add openrouter
```

```toml
[agent.default]
model = "openrouter:anthropic/claude-haiku-5.5"
```

A model's ID has the company in front. [OpenRouter's list](https://openrouter.ai/models) shows them all. The key is in the variable `OPENROUTER_API_KEY`.

It works with every built-in [harness](../harnesses/README.md). For Claude Code, OpenRouter [guarantees that it works](https://openrouter.ai/docs/guides/coding-agents/claude-code-integration) only with models that Anthropic itself runs.

## Who runs the model

Several companies may run the same model, and OpenRouter chooses one for each request. For an LLM, `options` can have [its rules for that](https://openrouter.ai/docs/guides/routing/provider-selection):

```toml
[llm.judge]
model = "openrouter:google/gemini-4-neon"
options = { provider = { require_parameters = true } }
```

This one refuses a request that nobody can answer in full. Without it, OpenRouter leaves out what a model does not know, such as the JSON schema that the judge of a [rubric](../pipelines.md#rubrics) needs. For agents, set such rules in your account at OpenRouter.

## Cost

The cost of an LLM is what OpenRouter took from your account for each request. If you gave OpenRouter a key of your own for the company behind a model, what that company asks is not in it.

The cost of an agent is what [its harness works out](../harnesses/README.md) from its own list of prices. It can differ from your bill, because the companies that run a model may ask different prices.

## Not tried yet

We had no key for OpenRouter. We looked at the requests that Pi sends with this provider, and at how OpenRouter answers a wrong key. What this page says about the rest comes from its documentation.
