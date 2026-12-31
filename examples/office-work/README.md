# Office work

This pipeline takes a real document, such as an audit report, and an occupation. It makes a task in which a manager asks a colleague for a memo or a workbook that rests on the document, with the other files for it, the right answer, and a weighted rubric.

In its first finished task, a manager at a bank asks how much of a $12 million loan the bank should keep. Two others offer to take a part, and the bank's own standard limits what it may hold.

## How it works

![From a document to a Harbor task: judges sort out documents, the author writes the task, a judge, a filter and attackers send it back, and Harbor and a solver prove it](flow.svg)

One attacker knows the rubric and tries to get the points without the work. Another does the work without the rubric, and lists what is unclear. The pipeline drops the task if the solver never passes or the model answer fails even once.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Writer | Plans the task | `openai/gpt-6.2-sol` | `[llm.default]` |
| Author | Writes the request, all files, the right answer and the rubric | `openai/gpt-6.2-sol` | `[agent.default]` |
| Seed judge | Sorts out documents that cannot carry a task | `google/gemini-4-neon` | `[llm.seed_judge]` |
| Gate judge | Scores the task by nine criteria | `google/gemini-4-neon` | `[agent.judge]` |
| Filter | Looks for defects, with three votes | `google/gemini-4-neon` | `[agent.filter]` |
| Attackers | Look for ways around the work, and for doubts | `deepseek/deepseek-v4.1-flash-1214` | `[agent.attacker]` |
| Goal judge | Says whether the attackers' work serves its purpose | `google/gemini-4-neon` | `[agent.goal_judge]` |
| Grader | Grades inside the finished task | `google/gemini-4-neon` | `[pipeline.grader]` |
| Solver | Tries the finished task | `deepseek/deepseek-v4.1-flash-1214` | `[agent.solver]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set agent.judge.model=vercel:vendor/model`.

## What else you can change

- **Inputs.** An input is a folder with the document and an `item.json`, which has the occupation, the style of the request, and where the document comes from. Two are here, listed in [`inputs.json`](inputs.json). [The notes](NOTES.md#add-an-input) say how to add one.
- **Numbers.** `--set pipeline.rounds=4` for the rounds at the gate, and `--set pipeline.tries=5` for the solver.
- **Where it runs.** On Sail by default. For Docker or Modal, change `[sandbox.default]` and `[service.harbor.options]`, and take `SAIL_API_KEY` out of `pass_env`. We have not tried them here.

## Run it

You need a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and one for [Sail](../../docs/setup/sandboxes/sail.md). Run these commands from this folder.

```sh
uv tool install "../..[harbor,sail]" --with "harbor[sail]"
uv run fetch.py        # once: downloads the documents into items/
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:office_work -i inputs.json
minicomb show
minicomb export --to tasks/
```

A finished task is then in a folder with the name of the occupation, such as `tasks/contract-files-audit/task-accountants-and-auditors-<id>/`. `community-bank-peers` took 57 minutes and about $11.70 in one run. In another it took 86 minutes and about $21.60, because the filter sent the first task back.

## Source

Sections 4.1.6 and 4.1.10 of the [Beam report](https://arxiv.org/abs/2611.26358), which describe the process without code or prompts. We follow its steps and numbers. The prompts, the criteria, the kinds of defects and the grader are ours. [The notes](NOTES.md) say where they differ.

## Good to know

- **A finished task needs a key for a model,** because the grader is one. It sees only the files that were handed in.
- **Work with a serious fault can get the reward.** An attacker who knew the rubric got all points for right figures, with a false statement beside them that the rubric does not ask about.
- **We have only two finished tasks,** both from the same document, and the solver passed all three tries on each. [The notes](NOTES.md#what-our-runs-made) have more.
- **The document becomes a part of the task,** so its licence has to allow that.
