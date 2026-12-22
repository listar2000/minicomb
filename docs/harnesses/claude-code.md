# Claude Code

The harness `claude-code` runs [Claude Code](https://code.claude.com/docs) in the sandbox.

```toml
[agent.default]
harness = "claude-code"
model = "your/model"
```

## What it needs

- **An endpoint that answers Anthropic's Messages API,** as Vercel AI Gateway and OpenRouter do. Amazon Bedrock has it at [an address of its own](../endpoints/amazon-bedrock.md#the-address-of-a-model).
- **A network** in the sandbox, because Claude Code calls the model from there.
- **Nothing in the image.** The newest Claude Code is installed when the image has none. To fix the version, put a `claude` on the image's `PATH`. It has to be 2.1.321 or newer. An older one is refused, because it runs a program that the workspace's Git configuration names, and that program sees the key.

## The key

The endpoint's key is in the sandbox while the agent works, so the agent could read it. Use a key that can do little harm, such as one with a spending limit, or use [`pi`](pi.md).

Claude Code sets some variables for itself, such as `ANTHROPIC_API_KEY`. If [`pass_env`](../settings.md#keys-for-an-agent) names one of those, the agent does not get your value.

## What the agent sees

To Claude Code, the files in the workspace are only files. It uses no settings, hooks, MCP servers, skills or `CLAUDE.md` from there or from the home folder, because a workspace may come from anywhere, and those could send the key away. Put what the agent should know in the pipeline's prompt. Only settings for the whole system, in the image's `/etc/claude-code`, still count.

If the workspace is a Git repository, Claude Code also tells the model its status and its latest commits.

## Limits

- Tokens and cost are known only when a turn ends. The cost stays unknown when Claude Code made requests that it does not show, such as those of a subagent.
- Claude Code may send a failed request up to three more times before the turn fails. The display does not show that.
