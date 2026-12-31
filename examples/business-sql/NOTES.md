# Notes on Business SQL

For a reader who wants more than [the overview](README.md): each step, where we differ from the source, the results of our runs, and licences.

## The steps

An item is a blueprint: 13 values, such as the sector, the SQL technique, the flaw in the data and what the request only implies.

1. **Request, database, query.** The author writes one after the other. The database has 3–5 core tables and 1–2 distractor tables, such as an archive or a staging copy.
2. **Checks in code.** The database has to load and keep the numbers of tables and rows that its prompt gives. The query has to run in SQLite, leave the distractor tables alone, and not depend on the clock or on the order in which rows are stored.
3. **Five judges** score the request, the query, the database, the cleaning of the data and the use of the implied knowledge. One score of the 15 below 3 of 4 rejects the item. Nothing is repaired.
4. **What the result looks like.** The author names the columns and the order of the rows, and settles what the request leaves open. What the solver is there to infer is only pointed at, as in "last year as our budgets count it". Code compares this with the query. It refuses a name from the database, and a date that is in neither the request nor the query.
5. **A second copy of the database,** with more rows, and three to six wrong queries, each of which misses one rule. Code checks that each returns wrong rows on this copy. The author has three drafts for this step and three for the one before.
6. **The task.** Code puts it together, without the headers that name the distractor tables and with the tables sorted by name. Harbor checks that the right query passes, and that a missing one and a wrong one do not. By default a solver then tries it four times, for information only.

The task's tests compare the rows of the solver's query and of the right one on both copies, so a query of any shape can pass.

## Revising a task

With `pipeline.rounds` above 1, [`harden`](../../docs/pipelines.md#revising-a-task) keeps the first task that the solver sometimes passes and sometimes fails, provided the investigator blames every failure on the solver's work. If no round qualifies, the item is rejected. Set `pipeline.tries` to at least 2.

Each round pays for the solver's trials and, if any fail, an investigator who reads them. Between rounds the [reviser](prompts/harder.md) reads the trials and adjusts the request, database and query. Each attempt faces the same checks and five judges as a new draft.

In `to_find.txt` the reviser lists what the analyst has to work out and where to find it. The author gets this list and any faults the investigator found in the task. It repeats steps 4 and 5, leaving these inferences to the analyst and writing queries that miss them. Harbor checks the task again before the next trials. The solver never sees the list.

`record.json` gives the request, scores and solver result for the chosen task. It also lists the passes, valid trials and causes of failure in each round. The investigator's reasons could give away the solution, so they stay out of this file.

**More rules alone did not make this solver fail.** Both items were rejected after three rounds.

| | `6-course-enrollment` | `13-portfolio-management` |
| --- | --- | --- |
| Prompts | Without the list | With the list |
| Trials passed by round | 4/4, 4/4, 3/4 | 4/4, 4/4, 4/4 |
| Time | 18½ minutes | 14 minutes |
| Five judges | $1.50 for four drafts | $1.11 |
| Author | $0.32 | $0.33 |
| Reviser | $0.32 for three attempts | $0.29 |
| Investigator | $0.61 for one failure | No failures |
| Solver | $0.09 | $0.08 |
| Estimated total | $2.84 | $1.81 |

We estimated the solver's cost from its tokens at the model's public price.

For course enrollment, six sentences in the result description spelled out nearly the whole query. The solver failed once by returning course names as stored. The tests expected surrounding spaces removed, but the description said only “Course name.” The investigator blamed the task.

We drew item 13 with the same seed, 2026. Its blueprint called for Advanced SQL with frame clauses. Each revision added work, from a reporting calendar per portfolio to revised returns with a cutoff and then a rolling average across the year boundary. We found nothing unfair in the three tasks. The result description settled no rules in round 2 and five in round 3, most of them on the list. The task stayed too easy.

## Where we differ from the source

NVIDIA explains the process in [a post](https://docs.nvidia.com/nemo/datadesigner/latest/dev-notes/text-to-sql-for-nemotron-super). [A script](https://github.com/NVIDIA-NeMo/DataDesigner/blob/main/docs/assets/recipes/code_generation/enterprise_text_to_sql.py) has the prompts and scores. Steps 1 to 3 follow it, and steps 4 to 6 are ours, because the source makes text to train on and not tasks with tests.

| In the source | Here | Why |
| --- | --- | --- |
| MySQL, PostgreSQL and SQLite | SQLite only | |
| | The last lines of each prompt, for example that the request leaves the flaw and the rule unsaid, and that a distractor looks like the right table | |
| Code checks the syntax of the query | SQLite runs the query, and code counts tables and rows | The post names running it as the next step |
| One model is author and judge | The judge is of another family, has to quote, and hears what the author was told | It is stricter |
| [Rows are compared as sets](https://github.com/NVIDIA-NeMo/Gym/blob/main/resources_servers/bird_sql/eval_utils.py), on one database | [`grade.py`](grade.py) compares on two databases, counts duplicates, looks at the order if the request asks for one, and lets numbers differ by 0.01 | With 5–10 rows, a wrong query is sometimes right by luck |

[`draw.py`](draw.py) draws from the lists of the script, in [`values.toml`](values.toml), which are shorter than those that NVIDIA used.

## What one run made

All eight items, on 2026-12-29, with Claude Opus 5.6 as the author, GPT-6.2 Sol as the judge and DeepSeek V4.1 Flash as the solver, for $6.69. Five of the eight were done, two of them only after we had corrected two sentences for the judge. Items 2 and 8 were rejected because the request leaves too much open, and item 7 because the work of its query grows faster than the rows.

With the default models and one round, we ran item 6 twice, for about $0.60 and $0.55. The solver passed 1 of 4 tries on the first task and all 4 on the second.

- **The tasks are valid, and easy.** The solver passed all 20 tries on the five tasks, with queries of other shapes than ours.
- **The outcome is not steady.** Only judges rejected an item, and an earlier run rejected item 1 and kept item 2. NVIDIA kept 32% of 300,000.
- **Read a task that solvers fail.** In the first one of item 6, they also counted enrollments in an archive table, and nothing in the task says that this table does not count.
- **A wrong query can still pass.** Of 25 small changes we made to the right queries, the tests refused 22.
- **The request is dense.** The source's examples have 10 to 18 words, ours 40 to 47.

`items/` has the inputs 1 and 6. `python draw.py eight 8 2026` draws all eight again.

## Licences

The lists in `values.toml`, the texts in `judges.toml`, and `request.md`, `database.md` and `query.md` in `prompts/` are adapted from NVIDIA's script, Copyright (c) 2025 NVIDIA CORPORATION & AFFILIATES, [Apache 2.0](../../LICENSE), like this repository. We changed them as the table above says, and left out three values that give no rows to compare. `items/` are draws from those lists. The author makes up the people and numbers in a task, but may name real companies.
