# Claude Code

The harness `claude-code` runs [Claude Code](https://code.claude.com/docs).

```toml
[agent.default]
harness = "claude-code"
model = "vercel:anthropic/claude-opus-5.5"
```

The [provider](../providers/README.md) is `vercel`, `bedrock`, or a [proxy](../providers/proxy.md) that also answers Anthropic's Messages API at its address, as OpenRouter does.

What it has in common with the other harnesses is on [their page](README.md).

## What the agent sees

To Claude Code, the files in the workspace are only files. It uses no settings, hooks, MCP servers, skills or `CLAUDE.md` from there or from the home folder, because a workspace may come from anywhere, and those could send the key away. Put what the agent should know in the pipeline's prompt. Only settings for the whole system, in the image's `/etc/claude-code`, still count.

If the workspace is a Git repository, Claude Code also tells the model its status and its latest commits.

Claude Code sets some variables for itself, such as `ANTHROPIC_API_KEY`. If [`pass_env`](../settings.md#keys-for-an-agent) names one of those, the agent does not get your value.

## Settings

An agent's `options` are [Claude Code's own settings](https://code.claude.com/docs/en/settings), as they would be in its `settings.json`. For example:

```toml
[agent.default]
options = { effortLevel = "high" }
```

Check their names, because Claude Code ignores one that it does not know. The record shows them, so never put a key there.

## Limits

- Tokens and cost are known only when a reply ends. Claude Code works out the cost from its own list of prices, which has only Claude models. For others, minicomb [estimates it](../providers/README.md#what-it-costs).
- The key is a variable in the sandbox, and a command that the agent runs sees it too.
- Claude Code may send a failed request up to three more times before the reply fails. The page of the run does not show that.
