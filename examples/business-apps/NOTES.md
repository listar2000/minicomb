# Notes on Business apps

The details behind [the overview](README.md).

## The steps

What [the picture](README.md#how-it-works) leaves out:

- **Requests.** They come first, because they decide what the app has to be able to do. Code draws the working day and the names of people for them.
- **Database.** Every request has to be possible from the start. At most 10% of the statements may fail to load, each record has an `INSERT` of its own, and no table is empty.
- **Functions.** The app is one Python file, an [MCP](https://modelcontextprotocol.io) server over SQLite. It has to offer exactly the functions that the author listed before, as few as the requests need.
- **Tests.** Those of a task are a function that compares the database before and after. It must not crash on the unchanged database.
- **Proof.** [Harbor](../../docs/write/harbor.md) also has to refuse no work at all. In its one repair, the author may change the request, the solution, the near miss and the tests together. Only this request is dropped if it still fails.

A solver has two commands, `tool list` and `tool call NAME '{"argument": "value"}'`. They run as another user, so it cannot read the app's code or its database ([`Dockerfile`](task/environment/Dockerfile)).

## Where we differ from the source

These are the main differences from the [paper](https://arxiv.org/abs/2602.10090).

| In the source | Here | Why |
| --- | --- | --- |
| A task is one sentence with every parameter (App. A.2) | One to three sentences, as a colleague would say it, so the reader has to find the record. **This is the largest difference** | |
| Some tasks build on each other | Each stands alone, on a fixed day | |
| Sample data that makes every task possible (App. A.3) | At least ten times the records | Look-alikes, history, and more than one list of the app shows |
| FastAPI, SQLAlchemy and MCP | MCP and `sqlite3` | Less code. Ours also refuses bad input |
| A model judges the evidence, with four outcomes (§3.3.1) | Code alone: 1 or 0, and no reward if the verifier itself breaks off | A finished task needs no model. The paper finds this less robust (§6.2), so each task is proven first |
| Each new try starts from nothing, and the best of five is taken (App. A.3) | Five tries in one session, whose next message is the error. After that, the item is given up | The author can run what it writes |
| The agent makes one call at each step (App. A.4) | Commands in a shell | Any agent with a terminal can use them |

The source never proves that a task can be done, or that its verifier refuses wrong work. So the solution, the near miss, the checks in Harbor, the repair and the trials are ours.

The source's code has no licence, so nothing is copied from it, except for the head of the verifier, which is also in the data set. The prompts are our own words for what the paper asks of the model.

## What our runs made

On 2026-12-29 and 2026-12-30, with DeepSeek V4.1 Flash as the solver and ten tasks for each app. The first number in each pair is the source's own result for the same app.

| App | Author | Tables | Records | Functions | Lines of code | Time | Author's cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `contracts` | GPT-6.2 Sol | 10 / 15 | 70 / 6,240 | 27 / 22 | 1,364 / 1,127 | 34 min | $2.83 |
| `contracts` | GPT-6.2 Sol | 10 / 17 | 70 / 15,887 | 27 / 22 | 1,364 / 868 | 33 min | $2.97 |
| `contracts` | GPT-6.2 Sol | 10 / 17 | 70 / 6,214 | 27 / 19 | 1,364 / 692 | 26 min | $2.71 |
| `contracts` | GPT-6.2 Sol | 10 / 11 | 70 / 10,168 | 27 / 17 | 1,364 / 697 | 23 min | $3.50 |
| `contracts` | Claude Opus 5.6 | 10 / 15 | 70 / 7,816 | 27 / 20 | 1,364 / 1,571 | 42 min | $11.80 |
| `insurance-claims` | Claude Opus 5.6 | 14 / 15 | 87 / 8,610 | 20 / 21 | 1,483 / 1,109 | 51 min | $12.80 |

With GPT-6.2 Sol, we ran `insurance-claims` only with four tasks, which is not in the table.

- **58 of these 60 tasks were proven at the first try,** and the author repaired the other two. No request had to be dropped, so that has only been tried with scripted agents.
- **We ended the machine on purpose** in the third and the fourth run, and the run went on with a new one. Time and cost include what was made twice.
- **The verifiers were right, and a little strict.** For two apps, we tried 24 right and 66 wrong end states. They accepted all 24 and refused 58. The other 8 had a false remark beside right records. 3 of the 20 verifiers refused a harmless note. These numbers are from a prompt that did not welcome one. The one that is here does, and we have not measured it.

### The size of the machine

In a run with 4 processors all of them were busy. With 4 or with 8, the memory in use peaked at 1.4 GB. With `--set pipeline.at_once=10`, which makes ten tasks at once instead of five, it was 2.8 GB.

## Licences

The descriptions in `items/` are Snowflake's, under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) ([which ones](items/README.md)). All else here is part of minicomb and under its licence.
