# Settings

For anyone running a pipeline. `minicomb run` reads `minicomb.toml` from the current folder, or the file that `--settings` names.

A pipeline names its agents, LLMs and sandboxes. The settings say what each name means. A name without a table uses the table called `default`. What you can choose, and what each choice needs, is in the guides to [harnesses](harnesses/README.md), [endpoints](endpoints/README.md) and [sandboxes](sandboxes/README.md).

```toml
[run]
at_once = 4            # items at the same time
attempts = 3           # attempts in a loop
retries = 6            # retries after a transient error, about 5 minutes in all
retry_wait_s = 5       # wait before the first; each later wait is twice as long
item_timeout_s = 7200  # an item that takes longer fails; no limit by default

[pipeline]             # arguments of the pipeline
rounds = 3

[endpoint.default]
use = "openai"         # any OpenAI-compatible API
url = "https://ai-gateway.vercel.sh/v1"
key_env = "AI_GATEWAY_API_KEY"

[sandbox.default]
use = "modal"          # or "docker" or "sail"
image = "python:3.12"  # or build = "a/folder/with/a/Dockerfile"
cpus = 2
memory_mb = 4096
network = true
lifetime_s = 21600     # it is stopped after this long; a loop then goes on in a new one, a chat fails

[agent.default]
harness = "pi"         # or "claude-code"
provider = "vercel-ai-gateway"  # the harness's name for the service; without it, the url is used
model = "your/model"
endpoint = "default"
sandbox = "default"
turn_timeout_s = 3600  # a longer turn is stopped, and the checks run on what is there

[agent.judge]
provider = "vercel-ai-gateway"
model = "another/model"
options = { defaultThinkingLevel = "high" }  # settings of the harness's program
env = { NODE_ENV = "test" }  # variables for its sandbox; never a key

[llm.default]
model = "your/model"
options = { reasoning = { effort = "high" } }  # goes into each request to the model

[trials]
use = "harbor"

[trials.options]
environment = { type = "modal", kwargs = { sandbox_idle_timeout_secs = 1800 } }
retry = { max_retries = 2, min_wait_sec = 10 }
```

A table does not inherit from `default`: `[agent.judge]` above has the built-in value for each key it leaves out.

`options` is passed to the plug-in. For an LLM, it goes into each request to the model. For an agent, it holds the own settings of the harness's program, for [Pi](harnesses/pi.md#settings) or [Claude Code](harnesses/claude-code.md#settings). [Harnesses](harnesses/README.md#the-service-that-has-the-model) says what `provider` and `env` are for.

`--set agent.judge.model=some/model` overrides one value. It can be repeated. If the settings have no `[agent.judge]`, the other values are those of `default`. In a sandbox table, overriding `image` or `build` replaces the other one.

An unknown key is an error, so a spelling mistake cannot be ignored. So is a `--set` for an agent, LLM, sandbox or endpoint that the settings lack when its name is much like one that they have. So is a number that cannot work, such as `at_once = 0`, and a sandbox table with both `image` and `build`.

## Solvers

Harbor runs the agent that you give to `solve`, so some keys of its table mean something else:

| Key | For a solver |
| --- | --- |
| `harness` | A Harbor agent: its name, such as `terminus-2`, or `package.module:Class`. |
| `turn_timeout_s` | How long it may work on the task, or on each of its steps. A shorter limit of the task holds, unless only some of its steps have one. |
| `options` | Arguments of the Harbor agent. |
| `sandbox` | Not used. The task describes its environment, and `[trials]` says where it runs. |
| `provider`, `env` | An error when `solve` is called. Harbor's agent gets the endpoint's address and key. |
| `pass_env` | An error when `solve` is called, because Harbor makes the sandbox. `[trials]` has [a `pass_env` of its own](harbor.md#keys) for the keys that Harbor needs. |

[Harbor](harbor.md) says which of its agents to choose, where trials run, and which keys Harbor gets.

## Keys

`key_env` names an environment variable. Minicomb also reads a `.env` file beside `minicomb.toml`, and variables that are already set win. A run does not start while the key of an endpoint in the settings is missing. An agent has the key of its endpoint in [its sandbox](harnesses/README.md#the-key).

The settings file never holds a key, and minicomb replaces keys with `[secret]` in everything it writes to the record. When it saves a workspace, it replaces them in the workspace's own files too, so your pipeline sees the files that a resumed run would see. A value of fewer than eight characters does not count as a key, because some local services want a placeholder such as `none`.

### Keys for an agent

An agent may have to use a service from inside its sandbox, for example Modal, to try out what it wrote. `pass_env` names the variables that hold the key:

```toml
[agent.deployer]
model = "your/model"
pass_env = ["MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET"]
```

Their values come from the same places as the key of an endpoint, and a run does not start while one is missing. Only the sandbox of that agent has them. The sandboxes of other agents, those that a step or check opens, and trials do not. A key can still reach them through what the agent makes: a step gets its replies as they are, and in a chat also its files, in which the key is replaced only when the step ends. In `[agent.default]`, `pass_env` is an error, because an agent that you add later would get the keys unnoticed.

**The agent can read such a key, print it and send it anywhere,** and so can every program that it runs. Pass one that can do little harm: with few rights, a spending limit, and easy to revoke.

Minicomb replaces these values with `[secret]` as it does with other keys. It finds only a whole value of at least eight characters, exactly as it is in the variable or as JSON writes it. It does not find a part of one, or one that the agent encoded, compressed or spelled out with spaces. Name only keys here, because any other value, such as the name of a region, would be replaced in all files too. Such a value belongs in the agent's `env`, which the record shows as it is.

An agent never sees your value of a variable called `MODEL`, `MODEL_PROVIDER`, `MODEL_URL`, `MODEL_KEY`, `MODEL_KEY_NAME` or `MODEL_OPTIONS`, because minicomb gives its harness [variables of these names](harnesses/custom.md).
