# Settings

For anyone running a pipeline. `minicomb run` reads `minicomb.toml` from the current folder, or the file that `--settings` names.

A pipeline names its agents, LLMs, deciders and sandboxes. The settings say what each name means. A name without a table uses the table called `default`. So the shortest file has one line:

```toml
agent.default.model = "vercel:your/model"
```

`vercel` is a [provider](../setup/providers/README.md), which has models. You register it once on your machine. What you can choose, and what each choice needs, is in the guides to [providers](../setup/providers/README.md), [harnesses](../setup/harnesses/README.md) and [sandboxes](../setup/sandboxes/README.md).

This file has all the tables. Leave out what you do not need:

```toml
[run]
at_once = 4            # items at the same time
attempts = 3           # attempts in a loop
retries = 6            # retries after a transient error, about 5 minutes in all
retry_wait_s = 5       # wait before the first; each later wait is twice as long
item_timeout_s = 7200  # an item that takes longer fails, without the time of a pause; no limit by default

[pipeline]             # arguments of the pipeline
rounds = 3

[sandbox.default]
use = "docker"         # or "modal" or "sail"
image = "python:3.12"  # or build = "a/folder/with/a/Dockerfile"
cpus = 2
memory_mb = 4096
network = true
lifetime_s = 21600     # it is stopped after this long; the item then goes on in a new one

[agent.default]
model = "vercel:your/model"  # the provider, and the ID that it has for the model
harness = "pi"         # or "claude-code"
reply_timeout_s = 3600  # a longer reply is stopped, and the checks run on what is there
privileged = false     # true lets it run Docker, but only at Modal and Sail, as their pages say

[agent.judge]
model = "proxy:another-model"
options = { defaultThinkingLevel = "high" }  # settings of the harness's program
env = { NODE_ENV = "test" }  # variables for its sandbox; never a key

[llm.default]
model = "vercel:your/model"
options = { reasoning = { effort = "high" } }  # goes into each request to the model

[decider.default]      # the same keys as for an LLM
model = "openrouter:typesafe/jev-1.16"

[provider.proxy]       # only if this machine should not have to know it
url = "https://plans.example.com/v1"
key_env = "PROXY_KEY"

[service.render]       # a service that the pipeline has
pass_env = ["RENDER_KEY"]
options = { url = "https://render.example.com" }

[service.harbor.options]  # where the trials of Harbor tasks run
environment = { type = "modal", kwargs = { sandbox_idle_timeout_secs = 1800 } }
retry = { max_retries = 2, min_wait_sec = 10 }
```

All agents and commands of an item [share the sandbox](../write/under-the-hood.md#where-things-are) of `[sandbox.default]`, so make it larger if many work at once, or if they build something large.

On your own computer, minicomb needs about 50 MB of memory, and half a megabyte more for each thousand files that a running item keeps. So 35 items with 20,000 files each take about 400 MB. Lower `at_once` for much larger folders.

A key that you leave out has its built-in value. For `[run]`, `[sandbox.default]` and `[agent.default]`, those are the values above, but `item_timeout_s` and `model` have none. No table inherits from `default`: `[agent.judge]` has the built-in `reply_timeout_s`, whatever `[agent.default]` says.

`options` is passed to the plug-in. For a [service](../write/services.md), it holds what its class asks for. For an LLM or a [decider](../write/deciders.md), it goes into each request to the model. For an agent, it holds the own settings of the harness's program, for [Pi](../setup/harnesses/pi.md#settings) or [Claude Code](../setup/harnesses/claude-code.md#settings). `env` has variables for its sandbox. The record shows them, so never put a key there.

`--set agent.judge.model=vercel:some/model` overrides one value. It can be repeated. If the settings have no `[agent.judge]`, the other values are those of `default`, and if they have one with much the same name, `run` asks whether you meant that. In a sandbox table, overriding `image` or `build` replaces the other one.

## What overrides what

What is closer to the run counts more. Minicomb looks in this order and takes the first that it finds:

| | Settings | Keys |
| --- | --- | --- |
| 1. The command | `--set` and `--at-once` | |
| 2. The environment | | Variables that are already set |
| 3. The run's folder | `minicomb.toml`, or the file that `--settings` names | `.env` beside it |
| 4. This machine | `~/.minicomb/providers.toml` | `~/.minicomb/.env` |
| 5. Minicomb itself | The built-in value of each key, and the [built-in providers](../setup/providers/README.md) | |

- **The environment has only keys,** and the file of the machine only providers. So the settings file and the command say everything about a run, on every machine. `MINICOMB_HOME` names another folder than `~/.minicomb`.
- **A `[provider.<name>]` table counts as a whole.** One in `minicomb.toml` takes nothing from one with the same name on the machine, so an address never gets the key of another.

`minicomb run --dry` shows the result, and `minicomb providers` where each key is.

## What is checked before a run starts

Settings that cannot work are refused before anything starts, by `run` and by `run --dry`, with an error that says what to change. Every table counts, also one that the pipeline does not use.

- **A table by itself:** a key that minicomb does not know, a wrong type, a number that cannot work, such as `at_once = 0`, or both `image` and `build`.
- **An agent with its harness:** an option that Pi does not have, or Claude Code on Bedrock with a model of another company.
- **An agent with its sandbox:** a provider at `localhost`, which means the sandbox there, or `network = false` where the sandbox could not reach the model. All agents of an item work in the sandbox of `[sandbox.default]`. Docker has to answer and to have as many CPUs as it asks for. `run` also tries a container of an item for a moment, and `run --dry` does not. If an agent could also be a [solver](#solvers), a problem with its sandbox may show only when it starts. Another `[sandbox.<name>]` is for [`open_sandbox`](../write/pipelines.md#running-commands), and needs a `[sandbox.default]` beside it.
- **An LLM with its provider:** nothing answers at the address, or the service refuses the model or the key. If the service's list leaves a doubt, minicomb asks the model for a word.
- **A decider with its provider:** the provider [has no decision models](../write/deciders.md#which-providers-have-them), nothing answers there, or the service refuses the model or the key.
- **A service:** its options lack one that it needs or have one that it does not know, a key that it needs is not in `pass_env`, or the service itself refuses them.
- **An agent that a service runs:** the pipeline has no such service, or the service cannot run it. For Harbor, that is an agent or an option that Harbor does not know, or Docker Compose does not work.

What is probably a mistake, but not certainly, is only [a `note:`](cli.md#minicomb-run-pipeline-path). What minicomb cannot find out, such as a wrong key for a service that shows its list to everybody, fails the first item that needs it.

## Solvers

[Harbor](../write/harbor.md) runs the agent that you give to `solve`. So its table says `service = "harbor"`, and some other keys mean something else:

| Key | For a solver |
| --- | --- |
| `model` | The same as for other agents. Harbor's agent gets the provider's address and key. |
| `harness` | A Harbor agent: its name, such as `terminus-2`, or `package.module:Class`. |
| `reply_timeout_s` | How long it may work on the task, or on each of its steps. A shorter limit of the task holds, unless only some of its steps have one. |
| `options` | Arguments of the Harbor agent. |
| `env`, `pass_env`, `privileged` | An error, because Harbor makes the sandbox, as the task describes it. `[service.harbor]` says where, and has [a `pass_env` of its own](../write/harbor.md#keys) for the keys that Harbor needs. |

[Harbor](../write/harbor.md) says which of its agents to choose, where trials run, and which keys Harbor gets.

## Keys

A provider's `key_env` names an environment variable. It can also be in a `.env` file, [beside `minicomb.toml` or on the machine](#what-overrides-what). A run does not start while the key of a provider that its agents, LLMs and deciders use is missing. The key of an agent's provider [is not in its sandbox](../setup/harnesses/README.md#the-key), except with Bedrock.

The settings file never holds a key, and minicomb replaces keys with `[secret]` in everything it writes to the record. It does so in the files of a workspace too, after each reply and whenever your pipeline writes one, so the next call finds `[secret]` there. A file with a key in its name is not kept, and your pipeline cannot make one. A value of fewer than eight characters does not count as a key, because some local services want a placeholder such as `none`.

### Keys for an agent

An agent may have to use a service from inside its sandbox, for example Modal, to try out what it wrote. `pass_env` names the variables that hold the key:

```toml
[agent.deployer]
model = "vercel:your/model"
pass_env = ["MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET"]
```

Their values come from the same places as the key of a provider. Only that agent has them. In `[agent.default]`, `pass_env` is an error, because an agent that you add later would get the keys unnoticed.

**The agent can read such a key, print it and send it anywhere,** and so can every program that it runs. Pass one that can do little harm: with few rights, a spending limit, and easy to revoke.

Minicomb replaces these values with `[secret]` as it does with other keys. It finds only a whole value of at least eight characters, exactly as it is in the variable or as JSON writes it. It does not find a part of one, or one that the agent encoded, compressed or spelled out with spaces. Name only keys here, because any other value, such as the name of a region, would be replaced in all files too. Such a value belongs in the agent's `env`.

An agent never sees your value of a variable called `MODEL`, or whose name starts with `MODEL_`, because minicomb gives its harness [variables of such names](../setup/harnesses/custom.md).
