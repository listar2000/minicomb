# Feature rebuilding

This pipeline removes a working feature from an open-source project. The solver gets the remaining code and a description of the feature to rebuild. Hidden tests compare the result with the original.

One task restores `REPLACE` to [csvq](https://github.com/mithrandie/csvq), which runs SQL on CSV files. Its tests cover the statement, help text and command line completion.

## How it works

![From a codebase to a Harbor task: agents remove a feature, write tests from the original and clean up, code runs both versions, and an attacker, a solver and a judge decide whether the task stays](flow.svg)

Agents can repair their work through the cleaning step. After the judge reviews four trials, the solver tries eight more times, and the pipeline drops the task if all or none pass. Otherwise the judge investigates tests that failed at least twice in those eight trials.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Designer, tester, reviewer, cleaner | Make the task, one after the other | `openai/gpt-6.2-sol` | `[agent.default]` |
| Judge | Confirms a leak, and reads tries of the solver for unfair tests | `google/gemini-4-neon` | `[agent.judge]` |
| Attacker | Looks in the solver's sandbox for the removed code | `deepseek/deepseek-v4.1-flash-1214` | `[agent.attacker]` |
| Solver | Tries the finished task | `deepseek/deepseek-v4.1-flash-1214` | `[agent.solver]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set agent.judge.model=vercel:vendor/model`.

## What else you can change

- **Inputs.** An input is a file with a repository, a commit and the hash of its archive. Two are here, listed in [`inputs.json`](inputs.json). The project has to build and pass its tests without a network. [The notes](NOTES.md#the-inputs) say more.
- **Languages.** [`base/Dockerfile`](base/Dockerfile) has Go, Node.js, Python and C++. Add there what else a project needs.
- **Where it runs.** On Sail by default. For Docker or Modal, change `[sandbox.default]` and `[service.harbor.options]`, and take `SAIL_API_KEY` out of `pass_env`. We have not tried them here.

## Run it

You need a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and one for [Sail](../../docs/sandboxes/sail.md). Run these commands from this folder.

```sh
uv tool install "../..[harbor,sail]" --with "harbor[sail]"
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:rebuild_feature -i inputs.json
minicomb show
minicomb export --to tasks/
```

Beside `tasks/csvq/task-<feature>-<id>/`, `audit.json` has the judge's findings and `measured.json` the final trial results. One input took 42 minutes and about $5 with the default models.

## Source

[CodeMidas](https://arxiv.org/abs/2609.22068) by Xiaomi's LLM Core team and three universities made coding tasks for MiMo. We follow section 3 with our own code and prompts, borrowing [some rules](NOTES.md).

## Good to know

- **Few tasks survive.** The judge found faults in four of five tasks in [our last three runs](NOTES.md#what-our-runs-made).
- **Read the failures before you use a task.** Two that an earlier version kept were hard only because the description left a point open.
- **The tests run where the solver worked,** so a solver that cheats could disturb them. Nothing checks for that.
- **A finished task contains the project's code,** so the project's licence holds for it.
