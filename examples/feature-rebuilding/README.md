# Feature rebuilding

This pipeline takes an open-source codebase and removes a feature that works. The task is to build it again. The solver gets a description of what the feature did and the codebase without it, and hidden tests compare its work with what the original returned.

In one of its tasks, the solver adds the SQL statement `REPLACE` to [csvq](https://github.com/mithrandie/csvq), a tool that runs SQL on CSV files. Its tests run the statement, its help text and its completion on the command line.

## How it works

![From a codebase to a Harbor task: agents remove a feature, write tests from the original and clean up, code runs both versions, and an attacker, a solver and a judge decide whether the task stays](flow.svg)

Up to the cleaner, an agent may repair its work. After that, a task that fails is dropped.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Designer, tester, reviewer, cleaner | Make the task, one after the other | `openai/gpt-6.2-sol` | `[agent.default]` |
| Judge | Confirms a leak, and reads tries of the solver for unfair tests | `google/gemini-4-neon` | `[agent.judge]` |
| Attacker | Looks in the solver's sandbox for the removed code | `deepseek/deepseek-v4.1-flash-1214` | `[agent.attacker]` |
| Solver | Tries the finished task | `deepseek/deepseek-v4.1-flash-1214` | `[agent.solver]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set agent.judge.model=vercel:vendor/model`.

## What else you can change

- **Inputs.** An input is a file with a repository, a commit and the hash of its archive. [`inputs.json`](inputs.json) lists two. [The notes](NOTES.md#the-inputs) say what a project needs.
- **Languages.** [`base/Dockerfile`](base/Dockerfile) has Go, Node.js, Python and C++. Add what else a project needs.
- **Where it runs.** On Sail by default. For Docker or Modal, change `[sandbox.default]` and `[service.harbor.options]`, and take `SAIL_API_KEY` out of `pass_env`. We have not tried them here.

## Run it

You need keys for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and [Sail](../../docs/setup/sandboxes/sail.md). Run this in this folder. If you copied it out of the clone, write the path of the clone in place of `../..`.

```sh
uv tool install "../..[harbor,sail]" --with "harbor[sail]"
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:rebuild_feature -i inputs.json
minicomb show
minicomb export --to tasks/
```

A finished task is then a folder such as `tasks/csvq/task-<feature>-<id>/`. Beside it, `audit.json` has what the judge found in the first four trials, and `measured.json` the results of the last eight. With the default models, one input took 42 minutes and about $5.00.

## Source

[CodeMidas](https://arxiv.org/abs/2609.22068) by Xiaomi's LLM Core team and three universities, who made some of the coding tasks for the MiMo models in this way. We follow section 3 of the paper, which has neither code nor prompts, so [most of both](NOTES.md#where-we-differ-from-the-paper) is ours.

## Good to know

- **It keeps few tasks.** Of the five in [our last runs](NOTES.md#what-our-runs-made), it kept one. The judge found a fault in each of the others.
- **Read the failures before you use a task.** A description that leaves a point open can make an easy task look hard.
- **The tests run where the solver worked,** so a solver that cheats could disturb them. Nothing checks for that.
- **A finished task contains the project's code,** so the project's licence holds for it.
