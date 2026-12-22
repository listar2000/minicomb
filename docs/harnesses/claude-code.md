# Claude Code

The harness `claude-code` runs [Claude Code](https://code.claude.com/docs).

```toml
[agent.default]
harness = "claude-code"
model = "your/model"
```

The [endpoint](../endpoints/README.md) has to answer Anthropic's Messages API, as Vercel AI Gateway and OpenRouter do. Amazon Bedrock has it at [an address of its own](../endpoints/amazon-bedrock.md#the-address-of-a-model).

What it has in common with the other harnesses is on [their page](README.md).

## What the agent sees

To Claude Code, the files in the workspace are only files. It uses no settings, hooks, MCP servers, skills or `CLAUDE.md` from there or from the home folder, because a workspace may come from anywhere, and those could send the key away. Put what the agent should know in the pipeline's prompt. Only settings for the whole system, in the image's `/etc/claude-code`, still count.

If the workspace is a Git repository, Claude Code also tells the model its status and its latest commits.

Claude Code sets some variables for itself, such as `ANTHROPIC_API_KEY`. If [`pass_env`](../settings.md#keys-for-an-agent) names one of those, the agent does not get your value.

## Limits

- Tokens and cost are known only when a turn ends. The cost stays unknown when Claude Code made requests that it does not show, such as those of a subagent.
- Claude Code may send a failed request up to three more times before the turn fails. The display does not show that.
