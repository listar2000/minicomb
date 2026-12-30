# Notes on Business apps

For a reader who wants more than [the overview](README.md): each step, a comparison with the source, the results of our runs, and licences.

## The steps

1. **Requests.** Code draws a working day and names for people. The author writes ten requests of the app's users on that day. They decide what the app has to be able to do.
2. **Database.** It writes the schema, and then records with which every request can be done from the start. Code loads both. At most 10% of the statements may fail, each record has an `INSERT` of its own, and no table is empty.
3. **Functions.** It writes the shortest list of functions that serves the requests, and then the app: one Python file, an [MCP](https://modelcontextprotocol.io) server over SQLite. Code starts it and compares the functions that it offers with the list.
4. **Verifiers.** For each request, it writes a function that compares the database before and after, and says `complete` or `others`. Code runs it once on the unchanged database, where it must not crash.
5. **Proof.** For each request, another session, which does not see the verifier, writes a solution and a near miss: the same work with one mistake that is easy to make. Both have to run to their end. [Harbor](../../docs/harbor.md) has to accept the solution, and refuse the near miss and no work at all. If it does not, the author has one try to find out who is wrong. A request that then still fails is dropped.
6. **Trials.** A cheap solver tries each task twice. That is only for information.

A step that writes a file has five attempts, and what the checks find is the author's next message.

A solver has two commands, `tool list` and `tool call NAME '{"argument": "value"}'`. They run as another user, so it cannot read the app's code or its database ([`Dockerfile`](task/environment/Dockerfile)).

## What comes from the source, and what is ours

| Step in the source | Here | Why, if it differs |
| --- | --- | --- |
| 1,000 descriptions of apps, written by a model from 100 popular websites (§3.1) | These very descriptions. Two are in [`items/`](items/README.md) | They are published |
| Ten tasks for each app, which can be done through an API and after the login (§3.2, App. A.2, Fig. 12) | The same, in `requests.json`, with a mix of short and long ones | **The largest difference.** Theirs are one sentence with every parameter: "Schedule a new inspection for claim ID 777 with visit_date '2025-03-10' ...". Ours say in one to three what a colleague would, so the reader has to find the record. Each stands alone, on a fixed day; some of theirs build on each other |
| SQLite schema, run, at most 10% of the tables may fail (App. A.3, Fig. 13) | The same, but we count statements | |
| Sample data that makes every task possible, run, at most 10% may fail (App. A.3, Fig. 14 and 15) | The same, with at least ten times the records | Look-alikes, history, and more than one list of the app shows |
| Specification of a minimal set of functions (App. A.3, Fig. 16 and 17) | `interface.json` | No HTTP paths and methods, because there is no web server |
| One Python file with FastAPI, SQLAlchemy and MCP. It has to start and list its tools (App. A.3, Fig. 18 to 20) | One Python file with MCP and `sqlite3`. It has to start and list the tools of `interface.json` | Less code. Ours also refuses bad input, which the source's prompt forbids and its §6.1 names as the most common bug |
| For each task a function over the database before and after (App. A.3, Fig. 21), run once on the unchanged database (`verifier.py`) | The same, with the source's signature | The author may also read and try the app |
| Best with a model that judges the evidence, with four outcomes: 0.1 for a part of the work, and a broken app kept apart from a wrong agent. Or by code alone, with two (§3.3.1, §4.1) | Code alone: 1 or 0, and no reward if the verifier itself breaks off | A finished task needs no model. The paper finds this less robust (§6.2), because a synthetic app sometimes fails and a strict check then refuses right work. Here each task is proven first. Our first try refused right answers in prose, so answers are JSON with named fields |
| Another call sums up an error for a new try from nothing, at most five. Then the best try is taken (§3.3.1, App. A.3) | Five tries too, in one session, whose next message is the error itself | The author is an agent that can run what it writes, as the paper suggests. After five tries, the item is given up |
| The agent calls `list_tools` and `call_tool`, one call at each step (App. A.4) | The commands `tool list` and `tool call` in a shell | Any agent with a terminal can use them. It can also put calls into a loop, which the source's agents cannot |
| | **Ours:** the drawn day and names, the solution, the near miss, the three Harbor checks, one repair, the trials | The source never proves that a task can be done, or that its verifier refuses wrong work |

The source's code has no licence, so nothing is copied from it, except for the head of the verifier, which is also in the data set. The prompts are our own words for what the paper asks of the model.

## What our runs made

The first three runs were on 2026-12-29 and the last three on 2026-12-30, with DeepSeek V4.1 Flash as the solver. All but the first had the steps as they are here. The first number in each pair is the source's own result for the same app.

**The last four runs** had the default author, GPT-6.2 Sol, and made only `contracts`, with ten tasks each time. The fourth had a machine with 4 processors, and the fifth one with 8. We ended that machine on purpose after 17 minutes, and the run went on with a new one. Its time and cost include this: $0.45 was paid twice. We did the same in the sixth run, which made all ten tasks at once.

**The second run** had Claude Opus 5.6 as the author. It made both apps of `items/` in 51 minutes, two at a time.

| App | Author | Tables | Records | Functions | Lines of code | Time | Author's cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `contracts`, third run | GPT-6.2 Sol | 10 / 15 | 70 / 6,240 | 27 / 22 | 1,364 / 1,127 | 34 min | $2.83 |
| `contracts`, fourth run | GPT-6.2 Sol | 10 / 17 | 70 / 15,887 | 27 / 22 | 1,364 / 868 | 33 min | $2.97 |
| `contracts`, fifth run | GPT-6.2 Sol | 10 / 17 | 70 / 6,214 | 27 / 19 | 1,364 / 692 | 26 min | $2.71 |
| `contracts`, sixth run | GPT-6.2 Sol | 10 / 11 | 70 / 10,168 | 27 / 17 | 1,364 / 697 | 23 min | $3.50 |
| `contracts` | Claude Opus 5.6 | 10 / 15 | 70 / 7,816 | 27 / 20 | 1,364 / 1,571 | 42 min | $11.80 |
| `insurance-claims` | Claude Opus 5.6 | 14 / 15 | 87 / 8,610 | 20 / 21 | 1,483 / 1,109 | 51 min | $12.80 |

- **Of these 60 tasks, 58 were proven at the first try,** as were the 40 of the first run. In the fifth run, a verifier looked for a file that a finished task does not have, and refused the right solution. In the sixth, a wrong solution passed. The author repaired each in its one try. No request had to be dropped, so that has only been tried with scripted agents.
- **The tasks are still easy.** The solver passed all 94 trials on 47 tasks. Six trials on three others could not start, because a package that Harbor installs could not be downloaded for some minutes. (The 36% and 63% that strong models complete in the paper are with one call at each step, and 20 steps.)

**The first run** had an earlier version and Claude Opus 5.6 as the author, and made four apps in 91 minutes for $44.74. The other two were `freight` and `pharmacy`, `logistics_management_4` and `healthcare_pharmacy_management_1` in the data set.

- **The solver passed 79 of 80 trials.** The requests gave their own traps away ("if it is today, we're still in time"), and in two apps one list showed all records. So we changed the prompts: a request names no exception and no way to calculate, and a list ends at 50. That did not make the tasks hard enough.
- **The verifiers were right, and a little strict.** We put 24 right and 66 wrong end states through those of the first two apps. They accepted all 24 and refused 58. The other 8 had a false remark beside right records. But three verifiers refused a note that explains the work. We changed the prompt to welcome one. We have not repeated this for the later runs.

## Licences

The descriptions in `items/` are Snowflake's, under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) ([which ones](items/README.md)). All else here is part of minicomb and under its licence.
