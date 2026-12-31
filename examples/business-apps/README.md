# Business apps

This pipeline takes the description of a business app, such as one for insurance claims. It builds a small working copy of the app, and up to ten tasks for somebody who works with it. The solver uses the app from the command line. Then code compares the database, or an answer, with what the task asks for.

One of its tasks begins like this: "Karim Doyle and I have agreed on 9,400 in total for the collision damage to his delivery van, with the deductible already taken off. Please pay him what is still missing from that by check as a negotiated settlement, and close the claim."

## How it works

![From the description of an app to Harbor tasks: the author writes requests, a database, the app and the tests, code checks each, Harbor tries a solution and a near miss, and a solver tries the tasks](flow.svg)

A near miss is the same work with one mistake that is easy to make, and the tests have to refuse it. The session that writes it and the solution does not see the tests.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Author | Writes the app, the tasks, their tests and solutions | `openai/gpt-6.2-sol` | `[agent.default]` |
| Solver | Tries the finished tasks | `deepseek/deepseek-v4.1-flash-1214` | `[agent.solver]` |

There is no judge. Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set agent.default.model=vercel:vendor/model`.

## What else you can change

- **Inputs.** An input is a file with a name and a paragraph about the app. [`inputs.json`](inputs.json) lists two, and [the data set](https://huggingface.co/datasets/Snowflake/AgentWorldModel-1K) of the source has a thousand.
- **Numbers.** `--set pipeline.requests=5` for the tasks of an app, and `--set pipeline.tries=4` for the solver.
- **The size of the machine.** All agents of an app share one, with `cpus = 8`. Sail counts the processors of all running apps against your plan, so take [fewer](NOTES.md#the-size-of-the-machine) to run many side by side.
- **Where it runs.** On Sail by default. For Docker or Modal, change `[sandbox.default]` and `[service.harbor.options]`, and take `SAIL_API_KEY` out of `pass_env`. We have not tried them here.

## Run it

You need keys for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and [Sail](../../docs/setup/sandboxes/sail.md). Run this in this folder. If you copied it out of the clone, write the path of the clone in place of `../..`.

```sh
uv tool install "../..[harbor,sail]" --with "harbor[sail]"
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:build_app -i inputs.json
minicomb show
minicomb export --to tasks/
```

Each finished task is a folder such as `tasks/contracts/task-03-<name>-<id>/`. `report.json` beside them says how the solver did, which drops no task. With the default models, one app with ten tasks took 23 to 34 minutes and $3 to $3.60.

## Source

[Agent World Model](https://arxiv.org/abs/2602.10090) by Snowflake AI Research and UNC-Chapel Hill, which made 1,000 such apps and 10,000 tasks. We follow its steps up to the tests, with prompts of our own. The solution, the near miss and the proof in Harbor [are ours](NOTES.md#where-we-differ-from-the-source).

## Good to know

- **The tasks are easy.** The solver passed every trial that could start on the 60 tasks of [our six runs](NOTES.md#what-our-runs-made).
- **The tests can be too strict.** Some refused correct work with a harmless note.
- **One author writes the app, the tasks and the tests.** The proof in Harbor does not find a misunderstanding that is in all three.
- **With the default author, we ran only `contracts` in full.**
