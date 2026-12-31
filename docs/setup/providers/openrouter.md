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

It works with every built-in [harness](../harnesses/README.md). For Claude Code, OpenRouter [guarantees that it works](https://openrouter.ai/docs/guides/coding-agents/claude-code-integration) only with models that Anthropic itself runs. There, the agent's commands [can see the key](../harnesses/claude-code.md#limits).

## Who runs the model

Several companies may run the same model, and OpenRouter chooses one for each request. For an LLM, `options` can have [its rules for that](https://openrouter.ai/docs/guides/routing/provider-selection):

```toml
[llm.judge]
model = "openrouter:google/gemini-4-neon"
options = { provider = { require_parameters = true } }
```

This one refuses a request that nobody can answer in full. Without it, OpenRouter leaves out what a model does not know, such as the JSON schema that the judge of a [rubric](../../write/pipelines.md#rubrics) needs. For agents, set such rules in your account at OpenRouter.

A session [stays with one company](README.md#one-company-for-each-session), unless your rules have an `order`.

### A cache for Claude models

An LLM with a Claude model reads [nothing from a cache](README.md#one-company-for-each-session) unless its `options` have `cache_control = { type = "ephemeral" }`, as [OpenRouter's documentation](https://openrouter.ai/docs/guides/best-practices/prompt-caching) says. It pays off from the second message of a session on, because the first one costs more.

## Cost

OpenRouter says with each answer what it took from your account, and minicomb shows that. Some requests of Pi have only [an estimate](../harnesses/README.md#cost), which can be far off, because the companies that run a model ask different prices. If you gave OpenRouter a key of your own for the company behind a model, what that company asks is not in it.

## If you had it as a proxy

A `[provider.openrouter]` table with a `url` and no `use` is refused. With `use = "proxy"`, the table still means that address, and not the built-in provider.

Without the `url`, it means the built-in provider, which sends the key to `openrouter.ai`. So if the `url` was that of another service, take out its `key_env` too, and see that `OPENROUTER_API_KEY` is a key of OpenRouter.

## Before a run

OpenRouter shows its list of models to everybody. So minicomb notices a misspelt model before a run starts, but not a wrong key, or a model that the rules of your account at OpenRouter block. Those fail the first item that needs them, with what OpenRouter says about it.

## Not tried yet

GLM 5.3 and Gemini 4 Hydrogen work as LLMs, also with a JSON schema, and GLM 5.3 works as an agent in Pi and in Claude Code. We have not tried Claude and GPT models there. What this page says about them comes from OpenRouter's documentation.
