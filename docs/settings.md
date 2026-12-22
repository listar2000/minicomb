# Settings

For anyone running a pipeline. `minicomb run` reads `minicomb.toml` from the current folder, or the file that `--settings` names.

A pipeline names its agents, LLMs and sandboxes. The settings say what each name means. A name without a table uses the table called `default`.

```toml
[run]
at_once = 4            # items at the same time
attempts = 3           # attempts in a loop
retries = 3            # retries after a transient error
retry_wait_s = 5       # wait before the first; each later wait is twice as long
item_timeout_s = 7200  # an item that takes longer fails; no limit by default

[pipeline]             # arguments of the pipeline
rounds = 3

[endpoint.default]
use = "openai"         # any OpenAI-compatible API
url = "https://ai-gateway.vercel.sh/v1"
key_env = "AI_GATEWAY_API_KEY"

[sandbox.default]
use = "modal"          # or "docker"
image = "python:3.12"  # or build = "a/folder/with/a/Dockerfile"
cpus = 2
memory_mb = 4096
network = true
lifetime_s = 21600     # it is stopped after this long, so allow for your longest loop

[agent.default]
harness = "pi"         # or "claude-code" or "basic"
model = "your/model"
endpoint = "default"
sandbox = "default"
turn_timeout_s = 3600  # a longer turn is stopped, and the checks run on what is there

[agent.judge]
model = "another/model"
options = { reasoning = { effort = "high" } }

[llm.default]
model = "your/model"

[trials]
use = "harbor"
options = { environment = "modal" }
```

A table does not inherit from `default`: `[agent.judge]` above has the built-in value for each key it leaves out.

`options` is passed to the plug-in. For an agent or an LLM, it goes into each request to the model.

`--set agent.judge.model=some/model` overrides one value. It can be repeated. If the settings have no `[agent.judge]`, the other values are those of `default`. In a sandbox table, overriding `image` or `build` replaces the other one.

An unknown key is an error, so a spelling mistake cannot be ignored. So is a number that cannot work, such as `at_once = 0`, and a sandbox table with both `image` and `build`.

## Model services

An endpoint is a service that runs models. Minicomb supports two, and its live tests run against both:

| Service | `url` | `key_env` |
| --- | --- | --- |
| [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) | `https://ai-gateway.vercel.sh/v1` | `AI_GATEWAY_API_KEY` |
| [Amazon Bedrock](#amazon-bedrock) | `https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1` | `AWS_BEARER_TOKEN_BEDROCK` |

`use = "openai"`, which is the default, works with any other service that has an OpenAI-compatible chat completions API too. For OpenRouter, for example, `url` is `https://openrouter.ai/api/v1`. The name in `key_env` is up to you. For a service with another API, write [a plug-in](plugins.md).

### Amazon Bedrock

```toml
[endpoint.default]
url = "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1"
key_env = "AWS_BEARER_TOKEN_BEDROCK"

[agent.default]
model = "us.moonshotai.kimi-k3.1"

[llm.default]
model = "us.moonshotai.kimi-k3.1"
```

The key is an [Amazon Bedrock API key](https://docs.aws.amazon.com/bedrock/latest/userguide/api-keys.html). An AWS access key does not work. Your AWS account also has to be allowed to use the model.

The address names the region, and it depends on the model. The page of each model in [AWS's list](https://docs.aws.amazon.com/bedrock/latest/userguide/model-cards.html) shows its endpoint and its ID under "Programmatic Access", and whether AWS is about to retire it:

| Models | `url` |
| --- | --- |
| New ones, such as Kimi K3.1, GLM 5.4 and GPT | `https://bedrock-runtime.<region>.amazonaws.com/openai/v1` |
| Older open ones, such as DeepSeek V3.2 and MiniMax M2.5 | `https://bedrock-mantle.<region>.api.aws/v1` |
| A few, such as Gemma 4 and Grok 4.3 | `https://bedrock-mantle.<region>.api.aws/openai/v1` |

A new model has no ID for a single region. Use the one that starts with `global.`, or with `us.` if your region is in the US.

The older open models also answer at the first address. Do not use it for them: what they think is then part of their reply, so an LLM's reply is not the JSON that a rubric needs. To use models with different addresses in one run, give each address its own endpoint table, such as `[endpoint.older]`, and write `endpoint = "older"` for the agent or LLM.

Some things are different on Bedrock:

- **Cost.** Bedrock does not say what a request cost, so minicomb shows `$ ?`. It does count the tokens.
- **Long replies.** Many of the older models stop after 8,192 output tokens unless a request asks for more, for example with `options = { max_tokens = 32000 }`.
- **gpt-oss.** These models often write a few words before the JSON that they are asked for. Choose another model for an LLM that judges.
- **Claude.** On Bedrock, Claude models have no chat completions API, so only `claude-code` can use them. Its address is `https://bedrock-runtime.<region>.amazonaws.com/anthropic/v1`.
- **Not tried yet.** We had no access to Claude, GPT and GLM 5.4 on Bedrock. For JSON schemas, AWS describes GPT only without streaming, and minicomb always streams. So try a GPT model with your rubric before a long run.

## Solvers

Harbor runs the agent that you give to `solve`, so some keys of its table mean something else:

| Key | For a solver |
| --- | --- |
| `harness` | A Harbor agent: its name, such as `terminus-2`, or `package.module:Class`. |
| `turn_timeout_s` | How long it may work on the task, or on each of its steps. A shorter limit of the task holds, unless only some of its steps have one. |
| `options` | Arguments of the Harbor agent. |
| `sandbox` | Not used. The task describes its environment, and `[trials]` says where it runs. |

A solver has to name its harness, so it needs a table of its own. The default, `pi`, does not work there, because Harbor's agent of that name refuses the endpoint's address without more options. `basic` is not a Harbor agent.

`terminus-2` runs on your machine and works in the task's sandbox from there. Most other Harbor agents, such as `claude-code`, are installed in that sandbox and need the key there, so the solver could read it. With `docker`, the key is then also in the list of processes of your machine while a command of the agent runs. If the solver should have no network, write `network_mode = "no-network"` under `[agent]` in `task.toml`. Harbor then installs the agent first, and still lets it reach its endpoint. Under `[environment]`, it could not install one.

`environment` in the options of `[trials]` can be `modal`, or any type of Harbor environment that needs no key, such as `docker`. Other services do not work, because Harbor takes their keys only from environment variables, where a task could read them. Variables for a proxy, such as `HTTPS_PROXY`, are not passed on to Harbor either, because they can hold a password.

## Keys

`key_env` names an environment variable. Minicomb also reads a `.env` file beside `minicomb.toml`, and variables that are already set win. A run does not start while the key of an endpoint in the settings is missing.

The settings file never holds a key, and minicomb replaces keys with `[secret]` in everything it writes to the record. When it saves a workspace, it replaces them in the workspace's own files too, so your pipeline sees the files that a resumed run would see. A value of fewer than eight characters does not count as a key, because some local services want a placeholder such as `none`.
