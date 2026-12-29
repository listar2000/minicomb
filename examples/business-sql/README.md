# Business questions for a messy database

This pipeline makes tasks in which a solver gets a small database and one sentence from a manager, and has to write the SQL query that answers it. The rows have flaws like those of a real system, the sentence leaves something to infer, and some tables only look right.

It follows the process with which NVIDIA made 96,500 training samples for Nemotron 3 Super: [the post](https://docs.nvidia.com/nemo/datadesigner/latest/dev-notes/text-to-sql-for-nemotron-super) explains it, [the script](https://github.com/NVIDIA-NeMo/DataDesigner/blob/main/docs/assets/recipes/code_generation/enterprise_text_to_sql.py) has every prompt and score, and page 23 of [the technical report](https://research.nvidia.com/labs/nemotron/files/NVIDIA-Nemotron-3-Super-Technical-Report.pdf) sums it up. NVIDIA's process ends with a request, a database and a query that has not been run. Ours goes on and makes a Harbor task whose tests run the query.

It shows a pipeline of plain questions to an `LLM`, with no agent until a solver tries the finished task.

## Run it

You need a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and one for [Sail](../../docs/sandboxes/sail.md), where the trials run. Install minicomb with the extra `harbor`, and add `--with "harbor[sail]"`. Then, from this folder:

```sh
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:make_task items/ --only 6-course-enrollment --out runs/first
minicomb show runs/first
```

Without `--only`, it runs all eight items. Most items are rejected, as in the original.

Everything is set in [`minicomb.toml`](minicomb.toml). To try another author, change `[llm.default]`, which writes everything. The judge and the solver have tables of their own, so that they stay the same. The trials can also run on Docker or Modal: change `environment`, and take `SAIL_API_KEY` out of `pass_env`. We have not tried that.

## How it works

An item is a blueprint: 13 values, such as the sector, the SQL technique, the flaw in the data and what the request only implies.

1. **Request, database, query.** The author writes each from the blueprint and from what came before. The database has 3–5 core tables and 1–2 distractor tables, which only look useful.
2. **Checks in code.** The database has to load and keep the counts that its prompt gives. The query has to run in SQLite, leave the distractor tables alone, and not depend on the clock or on the order in which rows are stored.
3. **Five judges** score the request, the query, the database, the cleaning of the data and the use of the implied knowledge. Each of the 15 scores has to be at least 3 of 4. Nothing is repaired: one low score rejects the item.
4. **What the result looks like.** The author names the columns and the order of the rows, and settles what the request leaves open. Code checks this against the query, and that it gives away no name from the database.
5. **A second copy of the database,** with other rows, and three wrong queries that a hasty analyst could write. Code checks that the right query returns something else on this copy, and that each wrong query fails on one of the two. For this step and the one before, the author has three drafts.
6. **The task.** Code puts it together, and Harbor tries it: the right query passes, and neither a missing query nor a wrong one does. Then a solver tries it four times. Its result is written down and decides nothing.

The task's tests run the solver's query and the right one on both copies and compare the rows. A query of any shape passes if its rows are right.

## What comes from the source, and what is ours

| Step in the source | What we do | Why it differs |
| --- | --- | --- |
| Draw the values (script, stage 1) | [`draw.py`](draw.py) draws from the same lists, in [`values.toml`](values.toml) | Three values are left out, because they give no rows to compare. The full lists of the report (60 sectors, about 700 topics) are not public. |
| Write the request (`PROMPT_GEN`), the database (`SCHEMA_GEN`) and the query (`SQL_GEN`) | The same three questions in the same order, with the source's words, in [`prompts/`](prompts) | SQLite only, where the source also makes MySQL and PostgreSQL. We added "reply with only …" and the version of SQLite. |
| Check the syntax with a linter (post, "Quality Waterfall") | SQLite runs the query. Code also counts tables and rows | Stricter. The post names running the query as its next step. |
| Five judges, 15 scores from 0 to 4 (script, `JUDGE` and `SCORES`) | The same judges and scales, in [`judges.toml`](judges.toml) | The source has one model as author and judge. Our judge is of another family, and has to quote what it means. We told three judges what the author's prompts demand, because ours took points off for it. |
| Keep an item if all scores are at least 3 (post) | The same | |
| – | Ours: steps 4 to 6 above, with [`deliverable.md`](prompts/deliverable.md), [`second_copy.md`](prompts/second_copy.md) and [`task/`](task) | The source makes text to train on, not tasks with tests. |
| Compare the rows as sets, on one database ([`bird_sql` in NeMo Gym](https://github.com/NVIDIA-NeMo/Gym/blob/main/resources_servers/bird_sql/eval_utils.py), for the BIRD benchmark) | [`grade.py`](grade.py) compares on two databases, counts duplicates, looks at the order if the request asks for one, and lets numbers differ by 0.01 | With 5–10 rows in a table, a wrong query is often right by luck. |

## What one run made

All eight items, on 2026-12-29, with Claude Opus 5.6 as the author, GPT-6.2 Sol as the judge and DeepSeek V4.1 Flash as the solver, three items at a time. It took 6:36 minutes and about $3.14: $2.30 for the author, $0.78 for the judge, and an estimated $0.06 for the solver and the sandboxes.

| Item | Outcome | Time | Models |
| --- | --- | --- | --- |
| `5-portfolio-management` | done, solver 4 of 4 | 4:33 | $0.59 |
| `6-course-enrollment` | done, solver 4 of 4 | 3:40 | $0.46 |
| the other six | rejected by the judges | 1:15 to 2:19 | $0.26 to $0.47 each |

Two of eight is 25%. NVIDIA kept 32% of 300,000, but the numbers do not compare: eight items are few, and the judges differ.

- **What stopped the six.** The query's "scalability" was too low in five of them, although the tables have ten rows at most. The other low scores were for a stilted request (2), a slow way to clean text (2) and a wrong reading of the implied knowledge (2). The outcome is not steady: in earlier runs, with other drafts, items 1 and 3 were done.
- **The two tasks are valid, and easy.** All eight tries of a small solver passed, with queries of other shapes than ours. The first query of one try overlooked a flaw in the data, and the solver found it by looking at what came back.
- **The request is one long sentence.** The source asks for that. A real manager would write three.
- **The hidden rows are few,** like the visible ones. A wrong query that none of the three wrong ones resembles can still pass.

## Add an item

Draw more blueprints with a folder, a count and a seed. `items/` came from `python draw.py items 8 2026`, and none was exchanged.

```sh
python draw.py more-items 20 7
```

Or write a `blueprint.json` by hand. The values are only words in prompts, so your own sector or flaw works too.

## Licences

The lists in `values.toml`, the texts in `judges.toml`, and `request.md`, `database.md` and `query.md` in `prompts/` are adapted from NVIDIA's script, Copyright (c) 2025 NVIDIA CORPORATION & AFFILIATES, [Apache 2.0](https://github.com/NVIDIA-NeMo/DataDesigner/blob/main/LICENSE). We changed them as the table above says. The blueprints in `items/` are draws from those lists and contain no data of anyone. The people and numbers in a finished task are made up by the author, who may name real companies, such as those in a portfolio.
