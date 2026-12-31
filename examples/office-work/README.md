# Office work

From a real document and an occupation, this pipeline makes a task in which a manager asks for a memo or workbook. A weighted rubric grades the result.

In one task, two banks offer to share a $12 million loan. How much should the lending bank keep under its own rules?

## How it works

![From a document to a Harbor task: judges sort out documents, the author writes the task, a judge, a filter and attackers send it back, and Harbor and a solver prove it](flow.svg)

One attacker knows the rubric and tries to score without doing the work. Another works without seeing the rubric and flags ambiguities. The pipeline drops the task if the solver never passes or the model answer fails even once.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Writer | Plans the task | `openai/gpt-6.2-sol` | `[llm.default]` |
| Author | Writes the request, documents, model answer and rubric | `openai/gpt-6.2-sol` | `[agent.default]` |
| Seed judge | Sorts out documents that cannot carry a task | `google/gemini-4-neon` | `[llm.seed_judge]` |
| Gate judge | Scores the task by nine criteria | `google/gemini-4-neon` | `[agent.judge]` |
| Filter | Casts three votes on each class of defects | `google/gemini-4-neon` | `[agent.filter]` |
| Attackers | Try to expose flaws | `deepseek/deepseek-v4.1-flash-1214` | `[agent.attacker]` |
| Goal judge | Says whether the attackers' work serves its purpose | `google/gemini-4-neon` | `[agent.goal_judge]` |
| Grader | Grades inside the finished task | `google/gemini-4-neon` | `[pipeline.grader]` |
| Solver | Tries the finished task | `deepseek/deepseek-v4.1-flash-1214` | `[agent.solver]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set agent.judge.model=vercel:vendor/model`.

## What else you can change

- **Inputs.** [`inputs.json`](inputs.json) lists two folders. [Add one](NOTES.md#add-an-input) with a document and an `item.json` giving the occupation, request style and source.
- **Limits.** `--set pipeline.rounds=4` at the gate, `--set pipeline.tries=5` for the solver.
- **Where it runs.** Sail by default. For Docker or Modal (both untried here), change `[sandbox.default]` and `[service.harbor.options]` and remove `SAIL_API_KEY` from `pass_env`.

## Run it

You need a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and one for [Sail](../../docs/sandboxes/sail.md). Run these commands from this folder.

```sh
uv tool install "../..[harbor,sail]" --with "harbor[sail]"
uv run fetch.py        # once: downloads the documents into items/
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:office_work -i inputs.json
minicomb show
minicomb export --to tasks/
```

Look in `tasks/contract-files-audit/task-accountants-and-auditors-<id>/`. One run of `community-bank-peers` took 57 minutes and $11.70. Another took 86 minutes and $21.60 after the filter sent the task back.

## Source

We follow sections 4.1.6 and 4.1.10 of [Beam](https://arxiv.org/abs/2611.26358). The [prompts, criteria, defect classes and grader](NOTES.md) are ours.

## Good to know

- **The grader needs a model key.** It sees only submitted files.
- **Wrong work can pass.** One attacker got full points for correct figures alongside a false claim outside the rubric.
- **[Both finished tasks](NOTES.md#what-our-runs-made) use one document.** The solver passed all three tries on each.
- **The document's licence must allow distribution** with the task.
