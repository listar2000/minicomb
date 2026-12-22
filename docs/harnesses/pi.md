# Pi

The harness `pi` runs [Pi](https://github.com/earendil-works/pi), an open-source agent program that works with any model. It is the default.

```toml
[agent.default]
harness = "pi"
model = "your/model"
```

## Install

Pi runs on the machine that runs minicomb. Install [Node.js](https://nodejs.org) 22.19 or newer, and then Pi, version 1.7 or newer:

```sh
npm install -g --ignore-scripts @earendil-works/pi-coding-agent@1
```

Without it, a run does not start when any agent in the settings has this harness, also a solver.

The [endpoint](../endpoints/README.md) needs an OpenAI-compatible chat completions API.

## How it works

Pi's tools read, write and edit files and run commands, all in the sandbox. Pi itself calls the model from your machine, so the endpoint's key never enters the sandbox.

Nothing that you set up for your own use of Pi counts, and no `AGENTS.md`, neither one on your machine nor one in the workspace. Put what the agent should know in the pipeline's prompt.

When the service says that a chat has become too long, Pi sums up the older part and goes on. For a model whose ID starts with `anthropic/`, it also marks what Anthropic should cache, which makes a long chat cheaper.

## Limits

- After 20 million characters, the middle of a command's output is cut out. The tools for reading and editing refuse a file of more than 10 MB. The model is told in both cases.
- Pi may send a failed request up to three more times before the turn fails. The display does not show that.
