# Business apps

This pipeline takes the description of a business app, such as one for insurance claims. It builds a small working copy of the app, with a database and the functions that its users need, and up to ten tasks for somebody who works with it. The solver uses the app from the command line, and code compares the database, or an answer, with what the task asks for.

One of the tasks that it made begins like this: "Karim Doyle and I have agreed on 9,400 in total for the collision damage to his delivery van, with the deductible already taken off. Please pay him what is still missing from that by check as a negotiated settlement, and close the claim."

## How it works

![From the description of an app to Harbor tasks: the author writes requests, a database, the app and the tests, code checks each, Harbor tries a solution and a near miss, and a solver tries the tasks](flow.svg)

A near miss is the same work with one mistake that is easy to make. The tests have to refuse it. Another session writes it and the solution, without seeing the tests.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Author | Writes everything: requests, database, app, tests, solutions and near misses | `openai/gpt-6.2-sol` | `[agent.default]` |
| Solver | Tries the finished tasks | `deepseek/deepseek-v4.1-flash-1214` | `[agent.solver]` |

If the final checks fail, the author gets one last session to see and repair the request, the solution, the near miss and the tests together.

There is no judge: code decides all. Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set agent.default.model=vercel:vendor/model`.

## What else you can change

- **Inputs.** An input is a file such as [`items/contracts.json`](items/contracts.json), with a name and a description of the app. One paragraph is enough. Two are here, listed in [`inputs.json`](inputs.json). [The data set](https://huggingface.co/datasets/Snowflake/AgentWorldModel-1K) of the source has a thousand.
- **Tasks for each app.** `--set pipeline.requests=5`.
- **Tries of the solver.** `--set pipeline.tries=4`.
- **The size of the machine.** All agents of an app share one, with `cpus = 8` and `memory_mb = 4096`. In a run with 4 processors all of them were busy, and with either number the memory in use peaked at 1.4 GB. With `--set pipeline.at_once=10`, ten tasks at once instead of five, it was 2.8 GB. Sail counts the processors of all apps that run at once against your plan, so take fewer to run many apps side by side.
- **Where it runs.** On Sail by default. For Docker or Modal, change `[sandbox.default]` and `[service.harbor.options]`, and take `SAIL_API_KEY` out of `pass_env`. We have not tried them here.

## Run it

You need a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and one for [Sail](../../docs/setup/sandboxes/sail.md). Run these commands from this folder.

```sh
uv tool install "../..[harbor,sail]" --with "harbor[sail]"
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:build_app -i inputs.json
minicomb show
minicomb export --to tasks/
```

Each finished task is then a folder such as `tasks/contracts/task-03-<name>-<id>/`, and `report.json` beside them says how the solver did. That result is for information only. With the default models, one app with ten tasks took 23 to 34 minutes and $3 to $3.60.

## Source

[Agent World Model](https://arxiv.org/abs/2602.10090) by Snowflake AI Research and UNC-Chapel Hill, which made 1,000 such apps and 10,000 tasks to train agents. We follow its steps up to the tests, with prompts of our own. The solution, the near miss and the proof in Harbor are ours. [The notes](NOTES.md) say where they differ.

## Good to know

- **The tasks are easy.** The solver passed all 114 tries of our last five runs.
- **The tests can be too strict.** In an earlier run, 3 of 20 refused a harmless note beside the right work. We changed a prompt for that, and have not measured it again.
- **One author writes the app, the tasks and the tests,** so a misunderstanding can be in all three. The proof in Harbor does not find that.
- **With the default author, we ran only one input in full,** four times, and the other one with four tasks. The runs before had Claude Opus 5.6. [The notes](NOTES.md#what-our-runs-made) have the results.
