# Business SQL

A manager asks a question in one loose sentence, and the answer is in a messy company database. This pipeline makes the question, the database and the right query, and turns them into a Harbor task. The solver has to write one SQL query, and the tests compare its rows with the right ones.

One of its tasks begins like this: "I'm heading into the budget review with finance and need to show where last year's tuition came from". The catch is that "last year" means the budget year, and only a table in the database says when that begins.

## How it works

![From a blueprint to a Harbor task: the author writes, code and a judge can drop the draft, Harbor tries the right and a wrong query, and a solver tries the task](flow.svg)

A blueprint says, for example, which industry the company is in, what is wrong with its data, and what the request only implies. The tests run every query on two copies of the database, because a wrong query can be right on one of them by luck.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Author | Writes the request, both databases, the right query and the wrong ones | `openai/gpt-6.2-sol` | `[llm.default]` |
| Judge | Scores the request, the database and the query | `google/gemini-4-neon` | `[llm.judge]` |
| Solver | Tries the finished task | `deepseek/deepseek-v4.1-flash-1214` | `[agent.solver]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set llm.judge.model=vercel:vendor/model`.

## What else you can change

- **Inputs.** An input is a blueprint. [`inputs.json`](inputs.json) lists two. `python draw.py more-items 20 7` draws 20 more into a new folder, for `minicomb run pipeline.py:make_task more-items/*.json`. Another number than 7 draws others.
- **Tries of the solver.** `--set pipeline.tries=8`.
- **Where the trials run.** On Sail by default. For Docker or Modal, change `[service.harbor.options]`, and take `SAIL_API_KEY` out of `pass_env`. We have tried Docker here, and not Modal.

## Run it

You need keys for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and [Sail](../../docs/setup/sandboxes/sail.md). Run this in this folder. If you copied it out of the clone, write the path of the clone in place of `../..`.

```sh
uv tool install "../..[harbor,sail]" --with "harbor[sail]"
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:make_task -i inputs.json
minicomb show
minicomb export --to tasks/
```

A finished task is then in a folder such as `tasks/6-course-enrollment/task-course-enrollment-<id>/`. The solver's result is in `record.json`, for information only. With the default models, one input took 4 minutes and about $0.55.

## Source

NVIDIA's [text-to-SQL recipe](https://docs.nvidia.com/nemo/datadesigner/latest/dev-notes/text-to-sql-for-nemotron-super), which made 96,500 training samples for Nemotron 3 Super. The steps up to the judge follow it closely. The rest [is ours](NOTES.md#where-we-differ-from-the-source), because the recipe ends with a query.

## Good to know

- **Most tasks are easy.** In [our main run](NOTES.md#what-one-run-made), which had another author and another judge, the solver passed all 20 tries.
- **Not every blueprint becomes a task.** In that run, five of eight did. The judge is not steady, so a second run may keep others.
- **With the default models, we have made only two tasks,** both from one blueprint.
