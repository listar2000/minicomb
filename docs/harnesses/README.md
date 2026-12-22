# Harnesses

A harness is the program that lets a model work in a sandbox. This page is for choosing one. You name it in the settings of an agent:

```toml
[agent.default]
harness = "pi"
model = "your/model"
```

| | [`pi`](pi.md), the default | [`claude-code`](claude-code.md) |
| --- | --- | --- |
| Models | Any that the endpoint has | Those that the endpoint offers through Anthropic's Messages API |
| Where it runs | On your machine | In the sandbox |
| What you install | Node.js and Pi | Nothing |
| The endpoint's key | Stays on your machine | Is in the sandbox, so the agent could read it |
| A sandbox without a network | Works | Does not work |
| Tokens and cost show up | After each request to the model | When a turn ends |
| [Sessions](../record.md) in the record | Kept | Not kept |

You can also [write your own](custom.md).

A pipeline does not know which harness its agents have. The prompt, the checks, and the problems that go back to the agent are the same with each.
