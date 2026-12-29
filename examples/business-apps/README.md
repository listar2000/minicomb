# Work in a company's app

This pipeline takes the description of a business application, such as one for insurance claims. It builds a small working copy of the app, with a database and the functions that its users need, and then up to ten tasks for somebody who operates it: "We paid Callum Ferreira twice for his stolen motorcycle, the same amount both times. Please void the later payout ..." Each is a [Harbor](https://www.harborframework.com) task that is graded by code.

It follows **Agent World Model** by Snowflake AI Research and UNC-Chapel Hill ([paper](https://arxiv.org/abs/2602.10090), [code](https://github.com/Snowflake-Labs/agent-world-model), [data](https://huggingface.co/datasets/Snowflake/AgentWorldModel-1K)), which made 1,000 such apps and 10,000 tasks to train agents that use tools.

## Run it

You need a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and one for [Sail](../../docs/sandboxes/sail.md). Install minicomb as `minicomb[sail,harbor]`, and add `--with "harbor[sail]"`. Then, from this folder:

```sh
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:build_app items/ --only insurance-claims --out runs/first
minicomb show runs/first
```

The tasks are in `runs/first/results/insurance-claims/tasks/`, and `report.json` beside them says what became of each request.

To try another author, change `[agent.default]` in [`minicomb.toml`](minicomb.toml), and nothing else: it writes everything, and the solver has a table of its own. Docker or Modal can take the place of Sail, which we have not tried: change `[sandbox.default]` and `environment`, and take `SAIL_API_KEY` out of `pass_env`.

## How it works

1. **Requests.** Code draws a working day and names for people. The author writes ten requests of the app's users on that day. They decide what the app has to be able to do.
2. **Database.** It writes the schema, and then records with which every request can be done from the start. Code loads both. At most 10% of the statements may fail, each record has an `INSERT` of its own, and no table is empty.
3. **Functions.** It writes the shortest list of functions that serves the requests, and then the app: one Python file, an [MCP](https://modelcontextprotocol.io) server over SQLite. Code starts it and compares the functions that it offers with the list.
4. **Verifiers.** For each request, it writes a function that compares the database before and after, and says `complete` or `others`. Code runs it once on the unchanged database, where it must not crash.
5. **Proof.** For each request, another chat, which does not see the verifier, writes a solution and a near miss: the same work with one mistake that is easy to make. Both have to run to their end. [Harbor](../../docs/harbor.md) has to accept the solution, and refuse the near miss and no work at all. If it does not, the author has one try to find out who is wrong. A request that then still fails is dropped.
6. **Trials.** A cheap solver tries each task twice. That is only for information.

A step that writes a file has five attempts, and what the checks find is the author's next message.

A solver has two commands, `tool list` and `tool call NAME '{"argument": "value"}'`. They run as another user, so it cannot read the app's code or its database ([`Dockerfile`](task/environment/Dockerfile)).

## What comes from the source, and what is ours

| Step in the source | Here | Why, if it differs |
| --- | --- | --- |
| 1,000 descriptions of apps, written by a model from 100 popular websites (§3.1) | Four of these very descriptions, in [`items/`](items/README.md) | They are published |
| Ten tasks for each app, which can be done through an API and after the login (§3.2, App. A.2, Fig. 12) | The same, in `requests.json`, with a mix of short and long ones | **The largest difference.** Theirs are one sentence with every parameter: "Schedule a new inspection for claim ID 777 with visit_date '2025-03-10' ...". Ours say in one to three what a colleague would, so the reader has to find the record. Each stands alone, on a fixed day; some of theirs build on each other |
| SQLite schema, run, at most 10% of the tables may fail (App. A.3, Fig. 13) | The same, but we count statements | |
| Sample data that makes every task possible, run, at most 10% may fail (App. A.3, Fig. 14 and 15) | The same, with at least ten times the records | Look-alikes, history, and more than one list of the app shows |
| Specification of a minimal set of functions (App. A.3, Fig. 16 and 17) | `interface.json` | No HTTP paths and methods, because there is no web server |
| One Python file with FastAPI, SQLAlchemy and MCP. It has to start and list its tools (App. A.3, Fig. 18 to 20) | One Python file with MCP and `sqlite3`. It has to start and list the tools of `interface.json` | Less code. Ours also refuses bad input, which the source's prompt forbids and its §6.1 names as the most common bug |
| For each task a function over the database before and after (App. A.3, Fig. 21), run once on the unchanged database (`verifier.py`) | The same, with the source's signature | The author may also read and try the app |
| Best with a model that judges the evidence, with four outcomes: 0.1 for a part of the work, and a broken app kept apart from a wrong agent. Or by code alone, with two (§3.3.1, §4.1) | Code alone: 1 or 0, and no reward if the verifier itself breaks off | A finished task needs no model. The paper finds this less robust (§6.2), because a synthetic app sometimes fails and a strict check then refuses right work. Here each task is proven first. Our first try refused right answers in prose, so answers are JSON with named fields |
| Another call sums up an error for a new try from nothing, at most five. Then the best try is taken (§3.3.1, App. A.3) | Five tries too, in one chat, whose next message is the error itself | The author is an agent that can run what it writes, as the paper suggests. After five tries, the item is given up |
| The agent calls `list_tools` and `call_tool`, one call at each step (App. A.4) | The commands `tool list` and `tool call` in a shell | Any agent with a terminal can use them. It can also put calls into a loop, which the source's agents cannot |
| | **Ours:** the drawn day and names, the solution, the near miss, the three Harbor checks, one repair, the trials | The source never proves that a task can be done, or that its verifier refuses wrong work |

The source's code has no licence, so nothing is copied from it, except for the head of the verifier, which is also in the data set. The prompts are our own words for what the paper asks of the model.

## What one run made

On 2026-12-29, **an earlier version of this pipeline** made all four apps, with Claude Opus 5.6 as the author and DeepSeek V4.1 Flash as the solver. It took 91 minutes, two apps at a time, and $44.74, nearly all of it for the author and $1.48 of it lost in a restart. The first number in each pair is the source's own result for the same app.

| App | Tables | Records | Functions | Lines of code | Time | Author's cost |
| --- | --- | --- | --- | --- | --- | --- |
| `insurance-claims` | 14 / 12 | 87 / 895 | 20 / 20 | 1,483 / 1,007 | 30 min | $10.33 |
| `contracts` | 10 / 14 | 70 / 1,232 | 27 / 21 | 1,364 / 1,350 | 37 min | $10.68 |
| `freight` | 24 / 19 | 95 / 2,383 | 37 / 23 | 2,200 / 1,101 | 43 min | $11.93 |
| `pharmacy` | 18 / 27 | 86 / 3,833 | 36 / 26 | 2,097 / 1,449 | 45 min | $11.01 |

- **All 40 tasks were proven at the first try.** So the repair and the dropping of a request have only been tried with scripted agents.
- **The tasks were easy.** The solver passed 79 of 80 trials, so they do not tell solvers apart. (The 36% and 63% that strong models complete in the paper are with one call at each step, and 20 steps.) Our requests gave their own traps away ("if it is today, we're still in time"), and in the first two apps one list showed all records.
- **The verifiers were right, and a little strict.** We put 24 right and 66 wrong end states through those of the first two apps. They accepted all 24 and refused 58. The other 8 had a false remark beside right records. But three verifiers refused a note that explains the work.

**The present code has not run from end to end with real models.** It has new prompts against what we found: requests name no exception and no way to calculate, a note is welcome, and a list ends at 50. New in code are the drawn day and names, an `INSERT` for each record, scripts that have to run to their end, and no reward when a verifier breaks off. A second run was stopped after the requests and schemas of two apps, so whether the tasks are harder now, and still fair, is open.

## Add an app

Make a folder in `items/` with a `scenario.json` that has a `name` and a `description`: what the app is for, what it keeps records of, and what people do with it. One paragraph is enough. The [data set](https://huggingface.co/datasets/Snowflake/AgentWorldModel-1K) has a thousand of them.

## Licences

The descriptions in `items/` are Snowflake's, under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) ([which ones](items/README.md)). All else here is part of minicomb and under its licence.
