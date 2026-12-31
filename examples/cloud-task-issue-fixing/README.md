# Issue fixing

This pipeline takes a source package, the research on one real failure, and makes a task from it: a small service with a hidden fault, a report from somebody who only sees what goes wrong, a repair, and tests. The service runs against [Floci](https://github.com/floci-io/floci), an emulator of AWS that starts without an account.

One task that it made is about a store of dataset versions. Its report begins: "The external-manifest service is failing reads with a generation mismatch even though the selected manifest is present and its bytes are intact." The fault only shows when a writer and a reader finish the same version at the same time.

## How it works

![From a source package to a Harbor task: the author writes a service with a fault, code tries the repair, a solver tries the task, and a steward says who is to blame for each failure, until the task is hard and fair](flow.svg)

When the solver still passes every try, or a failure was the task's fault, the steward revises the task. The revision goes through the same trials, and an editor refuses one that gives the fault away.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Author | Writes the service, its fault, the report, the repair and the tests | `us.anthropic.claude-opus-5-5` | `[agent.default]` |
| Steward | Judges each failed try, and revises the task | the same | `[agent.default]` |
| Editor | Reads what a revision tells the solver | the same | `[agent.default]` |
| Solver | Tries each version of the task | `deepseek.v3.2` | `[agent.solver]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set agent.steward.model=bedrock:...`. For another solver, change its name in `[pipeline]` too.

## What else you can change

- **Inputs.** None is here. [The notes](NOTES.md#what-a-source-package-has) say what a source package needs.
- **How hard a task has to be.** In `[pipeline]`, `trials` is how often the solver tries each version, `pass_ceiling` how many of these may pass, and `max_rounds` how many versions there can be.
- **Where it runs.** In Docker on your machine, with models on [Amazon Bedrock](../../docs/providers/bedrock.md).

## Run it

You need a Bedrock key, and Docker with at least 4 CPUs, 8 GB of memory and 30 GB of free disk. Put your source package in `inputs/mine/`, with `package/` inside it. Create `inputs.json` beside `pipeline.py` with the following line.

```json
{"items": [{"folder": "inputs/mine"}]}
```

Run these commands from this folder.

```sh
uv tool install "../..[harbor]"
export AWS_BEARER_TOKEN_BEDROCK=...
minicomb run pipeline.py:issue_fixing -i inputs.json
minicomb show
minicomb export --to tasks
```

`tasks/` then has a folder for each item: the task in `task/`, and how it ended in `record.json`.

On 2026-12-31, a run with v0.3.0 in Docker accepted the task after one round. It took 90 minutes and cost about $8. The solver's three trials ran together and took 60 of those minutes. We used Claude Opus 5.5 through Vercel AI Gateway for the author and the steward, and DeepSeek V3.2 on Amazon Bedrock for the solver.

In earlier runs at Sail and Modal with other models, one round took 15 minutes and cost about $1. A run with three rounds took 41 minutes and cost about $2.50.

## Source

Ours.

## Good to know

- **By default, the pipeline calls Claude directly on Amazon Bedrock.** We have only tried Claude through a gateway.
- **A task is kept however it ended.** Use only those whose `status` is `accepted`. [The notes](NOTES.md#how-a-task-can-end) explain the others.
- **Hard means hard for this solver.** A stronger one may pass every try.
