# Pi

The harness `pi` runs [Pi](https://github.com/earendil-works/pi), an open-source agent program that works with any model. It is the default.

```toml
[agent.default]
harness = "pi"
model = "vercel:your/model"
```

The [provider](../providers/README.md) can be of any kind. Pi knows `vercel` and `bedrock` by itself. Of a [proxy](../providers/proxy.md) it has only the address.

What it has in common with the other harnesses is on [their page](README.md).

## What the agent sees

Pi's tools read, write and edit files and run commands. The commands do not get the provider's key as a variable, so it does not show up in what `env` prints, unless [`pass_env`](../settings.md#keys-for-an-agent) names it.

Pi uses no settings, extensions, skills or `AGENTS.md` from the workspace or the home folder, because a workspace may come from anywhere. Put what the agent should know in the pipeline's prompt.

When a session becomes too long for the model, Pi sums up the older part and goes on.

## Settings

An agent's `options` are [Pi's own settings](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/settings.md), as they would be in its `settings.json`. For example, this lets the model think longer than Pi's default, `medium`:

```toml
[agent.default]
options = { defaultThinkingLevel = "high" }
```

Pi itself ignores a setting that it does not know, so minicomb refuses it before the run starts.

## With a proxy

Pi then knows nothing about the model:

- It has no price for it, so the cost is [an estimate](../providers/README.md#what-it-costs).
- Pi asks the model to think only if `options` has `defaultThinkingLevel`.
- Pi sets no limit for the length of a message, so the service's own holds. It sums up a session when the service says that it is too long.
- Pi marks nothing for a cache. Many services cache by themselves, but with a Claude model, a long session costs more.
- Recent GPT models may not work, because [chat completions limit them](../providers/proxy.md#gpt-models).

## Limits

- For a model that is not in Pi's list for `vercel` or `bedrock`, Pi takes the limits and the price of another model of that provider. Minicomb does not take that price, and [estimates the cost](../providers/README.md#what-it-costs) itself. If the ID is only a part of one in the list, the reply fails, and the error names that one.
- A command is stopped after 10 minutes, unless the agent gives another limit.
- Pi may send a failed request up to three more times before the reply fails. The page of the run does not show that.
