# Business SQL

A manager asks a question in one loose sentence. This pipeline builds a messy database and a Harbor task around it. The solver writes one SQL query. The tests compare its rows with the right ones on two copies of the database, because a wrong query can be right on one by luck.

One request begins "I'm heading into the budget review with finance and need to show where last year's tuition came from". Only a table in the database says when the budget year begins.

## How it works

![From a blueprint to a Harbor task: the author writes, code and a judge can drop the draft, Harbor tries the right and a wrong query, and a solver tries the task](flow.svg)

A blueprint sets the industry, the flaws in the data and what the request implies. The author can revise the description of the expected result and the second database with its wrong queries, with up to three drafts for each. The solver's result goes into `record.json` for information only.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Author | Writes the request, both databases, the right query and the wrong ones | `openai/gpt-6.2-sol` | `[llm.default]` |
| Judge | Scores the request, database, query, data cleaning and use of implied knowledge | `google/gemini-4-neon` | `[llm.judge]` |
| Solver | Tries the finished task | `deepseek/deepseek-v4.1-flash-1214` | `[agent.solver]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set llm.judge.model=vercel:vendor/model`.

## What else you can change

- **Inputs.** [`inputs.json`](inputs.json) lists two blueprints. `python draw.py more-items 20 7` draws 20 more for `minicomb run pipeline.py:make_task more-items/*.json`. Use a fresh folder each time and change the seed (7) for different blueprints.
- **Tries of the solver.** `--set pipeline.tries=8`.
- **Where the trials run.** On Sail by default. For Docker or Modal, change `[service.harbor.options]`, and take `SAIL_API_KEY` out of `pass_env`. We have tried Docker here, and not Modal.

## Run it

You need a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and one for [Sail](../../docs/sandboxes/sail.md). Run these commands from this folder.

```sh
uv tool install "../..[harbor,sail]" --with "harbor[sail]"
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:make_task -i inputs.json
minicomb show
minicomb export --to tasks/
```

Look in `tasks/6-course-enrollment/task-course-enrollment-<id>/` for the task. One input took 4 minutes and about $0.55 with the default models.

## Source

NVIDIA's [text-to-SQL recipe](https://docs.nvidia.com/nemo/datadesigner/latest/dev-notes/text-to-sql-for-nemotron-super) made 96,500 training samples for Nemotron 3 Super. We follow it through the judges, then [turn the query into a task](NOTES.md).

## Good to know

- **Most tasks are easy.** The solver passed all 20 tries in our main run. With the default models, one blueprint gave us two tasks. The solver passed 1 of 4 tries on the first because it counted archive rows too, and all 4 on the second.
- **Not every blueprint becomes a task.** Five of our eight did, and NVIDIA kept 32%. The judge is not steady, so a second run may keep others.
- **[Our main run](NOTES.md#what-one-run-made) used Claude Opus 5.6 as author and GPT-6.2 Sol as judge.**
