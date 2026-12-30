# Settings

For anyone running a pipeline. `minicomb run` reads `minicomb.toml` from the current folder, or the file that `--settings` names.

A pipeline names its agents, LLMs and sandboxes. The settings say what each name means. A name without a table uses the table called `default`. So the shortest file has one line:

```toml
agent.default.model = "vercel:your/model"
```

`vercel` is a [provider](providers/README.md), a service that has models. You register it once on your machine. What you can choose, and what each choice needs, is in the guides to [providers](providers/README.md), [harnesses](harnesses/README.md) and [sandboxes](sandboxes/README.md).

This file has all the tables. Leave out what you do not need:

```toml
[run]
at_once = 4            # items at the same time
attempts = 3           # attempts in a loop
retries = 6            # retries after a transient error, about 5 minutes in all
retry_wait_s = 5       # wait before the first; each later wait is twice as long
item_timeout_s = 7200  # an item that takes longer fails; no limit by default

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
sandbox = "default"
reply_timeout_s = 3600  # a longer reply is stopped, and the checks run on what is there
privileged = false     # true lets it run Docker, but only at Modal and Sail, as their pages say

[agent.judge]
model = "proxy:another-model"
options = { defaultThinkingLevel = "high" }  # settings of the harness's program
env = { NODE_ENV = "test" }  # variables for its sandbox; never a key

[llm.default]
model = "vercel:your/model"
options = { reasoning = { effort = "high" } }  # goes into each request to the model

[provider.proxy]       # only if this machine should not have to know it
url = "https://plans.example.com/v1"
key_env = "PROXY_KEY"

[trials]
use = "harbor"

[trials.options]
environment = { type = "modal", kwargs = { sandbox_idle_timeout_secs = 1800 } }
retry = { max_retries = 2, min_wait_sec = 10 }
```

At Modal and Sail, all agents and commands of an item share the sandbox of `[sandbox.default]`, so make it larger if many work at once, or if they build something large. With Docker, each has a sandbox of its own.

On your own computer, minicomb needs about 50 MB of memory, and half a megabyte more for each thousand files that a running item keeps: 35 items with 20,000 files each took 375 MB. A computer with 2 GB does not hold 35 items with 100,000 files each, so lower `at_once` for such folders. What a reply leaves outside its `writes`, such as the output of a build, does not count.

A key that you leave out has its built-in value. For `[run]`, `[sandbox.default]`, `[agent.default]` and `[trials]`, those are the values above, but `item_timeout_s` and `model` have none. No table inherits from `default`: `[agent.judge]` has the built-in `reply_timeout_s`, whatever `[agent.default]` says.

`options` is passed to the plug-in. For an LLM, it goes into each request to the model. For an agent, it holds the own settings of the harness's program, for [Pi](harnesses/pi.md#settings) or [Claude Code](harnesses/claude-code.md#settings). `env` has variables for its sandbox. The record shows them, so never put a key there.

`--set agent.judge.model=vercel:some/model` overrides one value. It can be repeated. If the settings have no `[agent.judge]`, the other values are those of `default`, and if they have one with much the same name, `run` asks whether you meant that. In a sandbox table, overriding `image` or `build` replaces the other one.

## What overrides what

What is closer to the run counts more. Minicomb looks in this order and takes the first that it finds:

| | Settings | Keys |
| --- | --- | --- |
| 1. The command | `--set` and `--at-once` | |
| 2. The environment | | Variables that are already set |
| 3. The run's folder | `minicomb.toml`, or the file that `--settings` names | `.env` beside it |
| 4. This machine | `~/.minicomb/providers.toml` | `~/.minicomb/.env` |
| 5. Minicomb itself | The built-in value of each key, and the providers `vercel` and `bedrock` | |

- **The environment has only keys.** No variable changes a setting, so the settings file and the command say everything about a run. The one variable of minicomb's own is `MINICOMB_HOME`, for another folder than `~/.minicomb`.
- **The file of the machine has only providers.** It says how to reach a service, and never what a run does. So a run does the same on another machine.
- **A `[provider.<name>]` table counts as a whole.** One in `minicomb.toml` takes nothing from one with the same name on the machine, so an address never gets the key of another. Only `--set` changes a single value of a table.

`minicomb run --dry` prints what came out of all this, and `minicomb providers` where each key is.

## What is checked before a run starts

Settings that cannot work are refused before anything starts, by `run` and by `run --dry`, with an error that says what to change. Every table counts, also one that the pipeline does not use.

- **A table by itself:** a key that minicomb does not know, a wrong type, a number that cannot work, such as `at_once = 0`, or both `image` and `build`.
- **An agent with its harness:** an option that Pi does not have, or Claude Code on Bedrock with a model of another company.
- **An agent with its sandbox:** a provider at `localhost`, which means the sandbox there, or `network = false` where the sandbox could not reach the model. At Modal and Sail, an agent's table has to say the same as `[sandbox.default]`, because they are one sandbox. With Docker, it may have another image, size or network, but Docker has to answer and to have as many CPUs. A table that only `open_sandbox` names may differ in everything.
- **An LLM with its provider:** nothing answers at the address, or the service refuses the model or the key. Minicomb looks for the model in the service's list. If that leaves a doubt, it asks the model for a word, with the LLM's `options`.
- **Harbor:** `[trials]` has an option that Harbor does not know, the extra `harbor` is missing, or an agent that only Harbor has needs Docker Compose and it does not work.

A run is refused only when the mistake is certain. What is likely to be one is [a `note:`](cli.md#minicomb-run-pipeline-items---out-record), such as a model of an agent that its service does not list, because the harness may know it under another name. What minicomb cannot find out shows only when an item needs it, and the item fails with the reason: what your own plug-ins refuse, a wrong key for a service that shows its list to everybody, or a model on Amazon Bedrock, which has no list. Claude Code ignores an option that it does not know.

## Solvers

Harbor runs the agent that you give to `solve`, so some keys of its table mean something else:

| Key | For a solver |
| --- | --- |
| `model` | The same as for other agents. Harbor's agent gets the provider's address and key. |
| `harness` | A Harbor agent: its name, such as `terminus-2`, or `package.module:Class`. |
| `reply_timeout_s` | How long it may work on the task, or on each of its steps. A shorter limit of the task holds, unless only some of its steps have one. |
| `options` | Arguments of the Harbor agent. |
| `sandbox` | Not used. The task describes its environment, and `[trials]` says where it runs. |
| `env`, `pass_env`, `privileged` | An error when `solve` is called, because Harbor makes the sandbox. `[trials]` has [a `pass_env` of its own](harbor.md#keys) for the keys that Harbor needs. |

[Harbor](harbor.md) says which of its agents to choose, where trials run, and which keys Harbor gets.

## Keys

A provider's `key_env` names an environment variable. It can also be in a `.env` file, [beside `minicomb.toml` or on the machine](#what-overrides-what). A run does not start while the key of a provider that its agents and LLMs use is missing. An agent has the key of its provider in [its sandbox](harnesses/README.md#the-key).

The settings file never holds a key, and minicomb replaces keys with `[secret]` in everything it writes to the record. It does so in the files of a workspace too, after each reply and whenever your pipeline writes one, so the next call finds `[secret]` there. A file with a key in its name is not kept, and your pipeline cannot make one. A value of fewer than eight characters does not count as a key, because some local services want a placeholder such as `none`.

### Keys for an agent

An agent may have to use a service from inside its sandbox, for example Modal, to try out what it wrote. `pass_env` names the variables that hold the key:

```toml
[agent.deployer]
model = "vercel:your/model"
pass_env = ["MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET"]
```

Their values come from the same places as the key of a provider, and a run does not start while one is missing. Only that agent has them. A step can still get one in a reply of the agent, because it gets replies as they are. In `[agent.default]`, `pass_env` is an error, because an agent that you add later would get the keys unnoticed.

**The agent can read such a key, print it and send it anywhere,** and so can every program that it runs. Pass one that can do little harm: with few rights, a spending limit, and easy to revoke.

Minicomb replaces these values with `[secret]` as it does with other keys. It finds only a whole value of at least eight characters, exactly as it is in the variable or as JSON writes it. It does not find a part of one, or one that the agent encoded, compressed or spelled out with spaces. Name only keys here, because any other value, such as the name of a region, would be replaced in all files too, and no file with it in its name would be kept. Such a value belongs in the agent's `env`, which the record shows as it is.

An agent never sees your value of a variable called `MODEL`, or whose name starts with `MODEL_`, because minicomb gives its harness [variables of such names](harnesses/custom.md).
