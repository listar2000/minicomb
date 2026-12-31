# Feature rebuilding

This pipeline takes an open-source codebase and removes a feature that works. "Build it" is then the task: the solver gets a description of what the feature did and the codebase without it, and hidden tests compare its work with what the original returned.

In one of the tasks that it made, the solver adds the SQL statement `REPLACE` to [csvq](https://github.com/mithrandie/csvq), a tool that runs SQL on CSV files. Its tests run the statement, its help text and its completion on the command line.

## How it works

![From a codebase to a Harbor task: agents remove a feature, write tests from the original and clean up, code runs both versions, and an attacker, a solver and a judge decide whether the task stays](flow.svg)

Up to the cleaner, an agent may repair its work. After that, a task that fails is dropped. The judge reads the first four tries, and then what two or more of the other eight failed.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Designer, tester, reviewer, cleaner | Make the task, one after the other | `openai/gpt-6.2-sol` | `[agent.default]` |
| Judge | Confirms a leak, and reads tries of the solver for unfair tests | `google/gemini-4-neon` | `[agent.judge]` |
| Attacker | Looks in the solver's sandbox for the removed code | `deepseek/deepseek-v4.1-flash-1214` | `[agent.attacker]` |
| Solver | Tries the finished task | `deepseek/deepseek-v4.1-flash-1214` | `[agent.solver]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set agent.judge.model=vercel:vendor/model`. The solver decides which tasks are too easy or too hard. A task is dropped if the solver passes all or none of the last eight trials.

## What else you can change

- **Inputs.** An input is a file with a repository, a commit and the hash of its archive. Two are here, listed in [`inputs.json`](inputs.json). The project has to build and pass its tests without a network. [The notes](NOTES.md#the-inputs) say more.
- **Languages.** [`base/Dockerfile`](base/Dockerfile) has Go, Node.js, Python and C++. Add there what else a project needs.
- **Where it runs.** On Sail by default. For Docker or Modal, change `[sandbox.default]` and `[service.harbor.options]`, and take `SAIL_API_KEY` out of `pass_env`. We have not tried them here.

## Run it

You need a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and one for [Sail](../../docs/setup/sandboxes/sail.md). Run these commands from this folder.

```sh
uv tool install "../..[harbor,sail]" --with "harbor[sail]"
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:rebuild_feature -i inputs.json
minicomb show
minicomb export --to tasks/
```

A finished task is then a folder such as `tasks/csvq/task-<feature>-<id>/`. Beside it, `audit.json` has the judge's findings on the first four trials and `measured.json` has the results of the last eight. With the default models, one input took 42 minutes and about $5.00.

## Source

[CodeMidas](https://arxiv.org/abs/2609.22068) by Xiaomi's LLM Core team and three universities, who made some of the coding tasks for the MiMo models in this way. We follow section 3 of the paper. It has neither code nor prompts, so both are ours, except for some rules in the prompts. [The notes](NOTES.md) say where they differ.

## Good to know

- **It keeps few tasks.** In our last three runs, it made five and kept one, because the judge found a fault in each of the others. [The notes](NOTES.md#what-our-runs-made) have the details.
- **Read the failures before you use a task.** Two that an earlier version kept were hard only because the description left a point open.
- **The tests run where the solver worked,** so a solver that cheats could disturb them. Nothing checks for that.
- **A finished task contains the project's code,** so the project's licence holds for it.
