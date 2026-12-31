# Business SQL

A manager asks a question in one loose sentence, and the answer is in a messy company database. This pipeline makes the database, the question and the right query, and turns them into a Harbor task. The solver has to write one SQL query, and the tests compare the rows that it returns with the right ones.

One of the tasks that it made begins like this: "I'm heading into the budget review with finance and need to show where last year's tuition came from". The catch is that "last year" means the budget year, and only a table in the database says when that begins.

## How it works

![From a blueprint to a Harbor task: the author writes, code and a judge can drop the draft, Harbor tries the right and a wrong query, and a solver tries the task](flow.svg)

A blueprint says, for example, which industry the company is in, what is wrong with its data, and what the request only implies. The tests run every query on two copies of the database, because a wrong query can be right on one of them by luck.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Author | Writes the request, both databases, the right query and the wrong ones | `openai/gpt-6.2-sol` | `[llm.default]` |
| Judge | Scores the request, the database, the query, how the data is cleaned, and how the implied knowledge is used | `google/gemini-4-neon` | `[llm.judge]` |
| Solver | Tries the finished task | `deepseek/deepseek-v4.1-flash-1214` | `[agent.solver]` |
| Investigator | Judges whether the solver or the task caused each failure | `google/gemini-4-neon` | `[agent.investigator]` |
| Reviser | Revises the request, database and query between rounds | `openai/gpt-6.2-sol` | `[agent.reviser]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set llm.judge.model=vercel:vendor/model`.

## What else you can change

- **Inputs.** An input is a blueprint. Two are here, listed in [`inputs.json`](inputs.json). `python draw.py more-items 20 7` draws 20 more, for `minicomb run pipeline.py:make_task more-items/*.json`. Another number than 7 draws others. Each draw needs a new folder.
- **Tries of the solver.** `--set pipeline.tries=8`.
- **Rounds.** `--set pipeline.rounds=3` gives the task up to three [rounds](NOTES.md#revising-a-task) to prove hard but fair. The default is one, for measurement only.
- **Where it runs.** On Sail by default. For Docker or Modal, change `[sandbox.default]` and `[service.harbor.options]`, and take `SAIL_API_KEY` out of `pass_env`. We have tried Docker here, and not Modal.

## Run it

You need a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and one for [Sail](../../docs/sandboxes/sail.md). Install minicomb with the extra `harbor`, and with `--with "harbor[sail]"`. Then, from this folder:

```sh
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:make_task -i inputs.json
minicomb show
minicomb export --to tasks/
```

A finished task is then in a folder such as `tasks/6-course-enrollment/task-course-enrollment-<id>/`. With the default models, one input took 4 minutes and about $0.55.

## Source

NVIDIA's [text-to-SQL recipe](https://docs.nvidia.com/nemo/datadesigner/latest/dev-notes/text-to-sql-for-nemotron-super), which made 96,500 training samples for Nemotron 3 Super. The steps up to the judge follow it closely. The rest is ours, because the recipe ends with a query. [The notes](NOTES.md) say where they differ.

## Good to know

- **Most tasks are easy.** The solver passed all 20 tries on the five tasks of our main run. With the default models we made two tasks from one blueprint. On the first it passed 1 of 4 tries, because it also counted the rows of an archive table, and on the second all 4.
- **Not every blueprint becomes a task.** Five of our eight did, and NVIDIA kept 32%. The judge is not steady, so a second run may keep others.
- **Our main run had other models:** Claude Opus 5.6 as the author and GPT-6.2 Sol as the judge. [The notes](NOTES.md#what-one-run-made) have its results.
