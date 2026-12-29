# Business questions for a messy database

This pipeline makes tasks in which a solver gets a small database and one sentence from a manager, and writes the SQL query that answers it. The rows have flaws like those of a real system, the sentence is meant to leave something to infer, and one table looks like the right one and is not.

It follows the process with which NVIDIA made 96,500 training samples for Nemotron 3 Super: [the post](https://docs.nvidia.com/nemo/datadesigner/latest/dev-notes/text-to-sql-for-nemotron-super) explains it, [a script](https://github.com/NVIDIA-NeMo/DataDesigner/blob/main/docs/assets/recipes/code_generation/enterprise_text_to_sql.py) has the prompts and scores, and page 23 of [the technical report](https://research.nvidia.com/labs/nemotron/files/NVIDIA-Nemotron-3-Super-Technical-Report.pdf) sums it up. That process ends with a query that has not been run. Ours goes on to a Harbor task whose tests run it.

## Run it

You need a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and one for [Sail](../../docs/sandboxes/sail.md), where the trials run. Install minicomb with the extra `harbor`, and add `--with "harbor[sail]"`. Then, from this folder:

```sh
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:make_task items/ --only 6-course-enrollment --out runs/first
minicomb show runs/first
```

Without `--only`, it runs all eight items, and some will be rejected.

To try another author, change `[llm.default]` in [`minicomb.toml`](minicomb.toml). The judge and the solver stay the same. The trials can also run on Docker or Modal, which we have not tried: change `environment`, and take `SAIL_API_KEY` out of `pass_env`.

## How it works

An item is a blueprint: 13 values, such as the sector, the SQL technique, the flaw in the data and what the request only implies.

1. **Request, database, query.** The author writes one after the other. The database has 3–5 core tables and 1–2 distractor tables, such as an archive or a staging copy.
2. **Checks in code.** The database has to load and keep the numbers of tables and rows that its prompt gives. The query has to run in SQLite, leave the distractor tables alone, and not depend on the clock or on the order in which rows are stored.
3. **Five judges** score the request, the query, the database, the cleaning of the data and the use of the implied knowledge. One score of the 15 below 3 of 4 rejects the item. Nothing is repaired.
4. **What the result looks like.** The author names the columns and the order of the rows, and settles what the request leaves open. What the solver is there to infer is only pointed at, as in "last year as our budgets count it". Code compares this with the query. It refuses a name from the database, and a date that is in neither the request nor the query.
5. **A second copy of the database,** with more rows, and three to six wrong queries, each of which misses one rule. Code checks that each returns wrong rows on this copy. The author has three drafts for this step and three for the one before.
6. **The task.** Code puts it together, without the headers that name the distractor tables and with the tables sorted by name. Harbor checks that the right query passes, and that a missing one and a wrong one do not. Then a solver tries it four times, for information only.

The task's tests compare the rows of the solver's query and of the right one on both copies, so a query of any shape can pass.

## What comes from the source, and what is ours

| Step in the source | What we do | Why it differs |
| --- | --- | --- |
| Draw the values (script, stage 1) | [`draw.py`](draw.py) draws from the same lists, in [`values.toml`](values.toml) | Three values give no rows to compare and are left out. The script itself has fewer than NVIDIA used: 10 of 60 sectors, 50 of about 700 topics, 18 of 89 SQL concepts and 4 of 12 kinds of task. |
| Write the request (`PROMPT_GEN`), the database (`SCHEMA_GEN`) and the query (`SQL_GEN`) | The same three questions, with the source's words, in [`prompts/`](prompts) | SQLite only, without MySQL and PostgreSQL. System prompts stand at the start of the message. The last lines of each prompt are ours: about 45 words that leave the flaw and the rule unsaid, a distractor that looks like the right table (as in the post, not in the script), a table for facts that only the company knows, made-up mail addresses, and one statement that scales. |
| Check the syntax (post, "Quality Waterfall") | SQLite runs the query. Code also counts tables and rows | Stricter. The post names running the query as its next step. |
| Five judges, 15 scores from 0 to 4 (script, `JUDGE` and `SCORES`), all at least 3 (post) | The same, in [`judges.toml`](judges.toml) | The script has one model as author and judge. Ours is of another family, and stricter: it has to quote, and gives 4 only if a point is met completely. All five hear from us what the author was told, because they took points off for it. |
| – | Ours: steps 4 to 6 above, with [`deliverable.md`](prompts/deliverable.md), [`second_copy.md`](prompts/second_copy.md) and [`task/`](task) | The source makes text to train on, not tasks with tests. |
| Compare the rows as sets, on one database ([`bird_sql` in NeMo Gym](https://github.com/NVIDIA-NeMo/Gym/blob/main/resources_servers/bird_sql/eval_utils.py)) | [`grade.py`](grade.py) compares on two databases, counts duplicates, looks at the order if the request asks for one, and lets numbers differ by 0.01 | With 5–10 rows, a wrong query is sometimes right by luck. |

## What one run made

All eight items, on 2026-12-29, with Claude Opus 5.6 as the author, GPT-6.2 Sol as the judge and DeepSeek V4.1 Flash as the solver. The first pass took 9:50 minutes and $4.39, and 3 of 8 were done. A judge had misread two sentences of ours. We corrected them and had the five rejected drafts judged again: 5 of 8 were done. We also corrected how the tests compare accented letters, and repeated item 4 from step 5. In all, it cost $6.69: $4.98 for the author, $1.37 for the judge, and an estimated $0.33 for the solver and the sandboxes. After the run, a review changed some checks and the tests' comparison of rows, and the author is now told that no column may have a default that reads the clock. The finished tasks and the solver's answers pass with the new code too.

| Item | Outcome |
| --- | --- |
| 1, 5, 6 | done; the flaw in all three is an empty reference |
| 3, 4 | done at the second judging; line breaks inside names, and accented letters |
| 2, 8 | rejected: the request leaves too much open |
| 7 | rejected: the work of the query grows faster than the rows |

- **The tasks are valid, and easy.** The solver passed all 20 tries on the final tasks, with queries of other shapes than ours.
- **The outcome is not steady.** Only judges rejected an item, and an earlier run rejected item 1 and kept item 2. NVIDIA kept 32% of 300,000, and our eight are too few to compare.
- **Read a task that no solver passes.** Before two repairs, our instruction hid that a word had a special meaning, and the tests told two forms of "ë" apart that look the same. No check looks for the next case.
- **A wrong query can still pass.** Of 25 small changes we made to the right queries, the tests refused 22.
- **The request is dense.** The source's examples have 10 to 18 words, ours 40 to 47.

## Add an item

`python draw.py more-items 20 7` draws 20 more with the seed 7. `items/` came from `python draw.py items 8 2026`, and none was exchanged. You can also write a `blueprint.json` by hand, with your own sector or flaw.

## Licences

The lists in `values.toml`, the texts in `judges.toml`, and `request.md`, `database.md` and `query.md` in `prompts/` are adapted from NVIDIA's script, Copyright (c) 2025 NVIDIA CORPORATION & AFFILIATES, [Apache 2.0](../../LICENSE), like this repository. We changed them as the table above says. `items/` are draws from those lists. The author makes up the people and numbers in a task, but may name real companies.
