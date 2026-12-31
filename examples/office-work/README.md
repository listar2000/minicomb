# Office work

This pipeline takes a real document, such as an audit report, and an occupation. It makes a task in which a manager asks a colleague for a memo or a workbook that rests on the document. A model grades the work by a weighted rubric.

In its first finished task, a manager at a bank asks how much of a $12 million loan the bank should keep. The bank's own standard limits what it may hold.

## How it works

![From a document to a Harbor task: judges sort out documents, the author writes the task, a judge, a filter and attackers send it back, and Harbor and a solver prove it](flow.svg)

One attacker knows the rubric and tries to get the points without the work. Another does the work without the rubric, and lists what is unclear.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Writer | Plans the task | `openai/gpt-6.2-sol` | `[llm.default]` |
| Author | Writes the request, all files, the right answer and the rubric | `openai/gpt-6.2-sol` | `[agent.default]` |
| Seed judge | Sorts out documents that cannot carry a task | `google/gemini-4-neon` | `[llm.seed_judge]` |
| Gate judge | Scores the task by nine criteria | `google/gemini-4-neon` | `[agent.judge]` |
| Filter | Votes three times on defects | `google/gemini-4-neon` | `[agent.filter]` |
| Attackers | Look for ways around the work | `deepseek/deepseek-v4.1-flash-1214` | `[agent.attacker]` |
| Goal judge | Judges the attackers' work by its purpose | `google/gemini-4-neon` | `[agent.goal_judge]` |
| Grader | Grades inside the finished task | `google/gemini-4-neon` | `[pipeline.grader]` |
| Solver | Tries the finished task | `deepseek/deepseek-v4.1-flash-1214` | `[agent.solver]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set agent.judge.model=vercel:vendor/model`.

## What else you can change

- **Inputs.** An input is a folder with a document and an `item.json`, which has the occupation and the style of the request. [`inputs.json`](inputs.json) lists two. [Add your own](NOTES.md#add-an-input).
- **Numbers.** `--set pipeline.rounds=4` for the gate, and `--set pipeline.tries=5` for the solver.
- **Where it runs.** On Sail by default. For Docker or Modal, change `[sandbox.default]` and `[service.harbor.options]`, and take `SAIL_API_KEY` out of `pass_env`. We have not tried them here.

## Run it

You need keys for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and [Sail](../../docs/setup/sandboxes/sail.md). Run this in this folder. If you copied it out of the clone, write the path of the clone in place of `../..`.

```sh
uv tool install "../..[harbor,sail]" --with "harbor[sail]"
uv run fetch.py        # once: downloads the documents into items/
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:office_work -i inputs.json
minicomb show
minicomb export --to tasks/
```

A finished task is then in a folder with the name of the occupation, such as `tasks/contract-files-audit/task-accountants-and-auditors-<id>/`. Our two runs of `community-bank-peers` took 57 and 86 minutes, and cost about $11.70 and $21.60.

## Source

Sections 4.1.6 and 4.1.10 of the [Beam report](https://arxiv.org/abs/2611.26358), which has neither code nor prompts. We follow its steps and numbers. The prompts, the criteria, the kinds of defects and the grader [are ours](NOTES.md#where-we-differ-from-the-source).

## Good to know

- **A finished task needs a key for a model,** because a model grades it.
- **Work with a serious fault can get the reward.** One memo got all points with a false statement that the rubric does not ask about.
- **We have only two finished tasks,** [both from one document](NOTES.md#what-our-runs-made). The solver passed all three tries on each.
- **The document becomes a part of the task,** so its licence has to allow that.
