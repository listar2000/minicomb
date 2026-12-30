# Proxy

A provider of the kind `proxy` is any address with an OpenAI-compatible API: a proxy in front of your subscription plans, a service such as OpenRouter, or a model on your own machine.

```sh
minicomb providers add proxy --url http://127.0.0.1:8317/v1
```

```toml
[llm.judge]
model = "proxy:gpt-6.3-astra"
```

The `url` is the address without `/chat/completions` at the end. The name `proxy` is only an example. Choose any, and add as many as you need.

## Your subscription plans

Minicomb does not sign in to a plan itself. A program beside it does, and answers at an address like any other service. We have tried [CLIProxyAPI](https://github.com/router-for-me/CLIProxyAPI), which knows the plans of ChatGPT (Codex), Claude, Antigravity, Copilot, Grok, Kimi and others, and changes with them.

1. Install it as [its guide](https://help.router-for.me/) says. In its `config.yaml`, set `host` to `127.0.0.1` and put a key of your own under `access`.
2. Sign in to each plan once, for example with `cli-proxy-api --codex-login`, and start it.
3. Register it with the command above, and give that key when it asks for one.

After that, `proxy:` in front of a model uses the plan that has it. When a plan is used up in the middle of a run, [the run ends and the same command goes on later](README.md#when-a-provider-stops-answering).

## At `localhost`

An address like `http://127.0.0.1:8317/v1` means the machine that calls it, and that depends on who does:

| Who | Where the calls come from | With `localhost` |
| --- | --- | --- |
| An LLM | Your machine | Works |
| An agent with a built-in harness | Its [sandbox](../sandboxes/README.md) | A run does not start |
| A [solver](../harbor.md) with Harbor's `terminus-2` | Your machine | Works |
| A solver with most other agents of Harbor, such as `codex` | Its sandbox | A run does not start |

For an agent in a sandbox, the proxy needs an address that the sandbox can reach. With Docker Desktop, that is [`http://host.docker.internal:8317/v1`](https://docs.docker.com/desktop/features/networking/networking-how-tos/) for a proxy on your machine. A sandbox in the cloud needs a public address. Use HTTPS there and a long key, because everybody who has the key can use up your plan. The key is also [in the sandbox](../harnesses/README.md#the-key).

## Which API it needs

An LLM and the harness `pi` use OpenAI's chat completions, and `claude-code` uses Anthropic's Messages API. CLIProxyAPI, OpenRouter and Vercel AI Gateway have both.

### GPT models

From GPT-5.4 on, [OpenAI's own chat completions](https://developers.openai.com/api/docs/guides/migrate-to-responses) take tools only when reasoning is off. An agent needs tools, so with `pi` it cannot use these models at an address that passes this limit on, such as OpenAI's. CLIProxyAPI translates the requests, and `pi` works there with GPT-6.3 and a `defaultThinkingLevel`. So does the provider [`vercel`](vercel.md). An LLM uses no tools, so the limit does not concern it.

## Cost

If the proxy says what a request cost, as OpenRouter does, minicomb shows that for an LLM. CLIProxyAPI does not, because a request on a plan has no price. Then, and for every agent, the cost is [an estimate](README.md#what-it-costs): what the same tokens would cost through an API. It helps to compare models and roles, and is not what you pay for the plan.
