# Questions that lead through the filings of two companies

This pipeline takes a listed company and writes a research task about its reports to the U.S. Securities and Exchange Commission (SEC). The solver gets clues that name nobody. It has to find the company they describe, take one fact from its filings, use this fact to find a second company, and answer a question about that one with a place, a number or a date.

The process is the one that Chroma published in March 2026 for the training data of its search model: [Context-1](https://www.trychroma.com/research/context-1), with [open code](https://github.com/chroma-core/context-1-data-gen/tree/0685d48a2bb864972f5968a4d30fd44a47c3b554). This example follows the part on SEC filings. It was written from the report and the code, and its results were not compared with Chroma's.

## Run it

From this folder, with a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and a [Sail](https://sailresearch.com) account:

```sh
uv run index.py        # once, about five minutes: downloads the filings into corpus/
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:research items/ --out runs/first
minicomb show runs/first
```

Each finished task is in `runs/first/results/<item>/task/`, and `research.json` beside it has the whole chain with its evidence.

The settings are in [`minicomb.toml`](minicomb.toml). To try another author, change `[agent.default]`: the verifier and the solver have tables of their own. Docker and Modal work too if you change `[sandbox.default]` and `[trials.options]`, but only Sail was tried.

## How it works

1. **Explore.** Code draws what kind of answer is wanted, and up to fourteen random chunks of the company's filings. An agent starts from these, searches on, and writes three clues, a question and its answer, with one chunk of the filings for each clue.
2. **Verify.** For each chunk, a model of another family copies out the words that prove a clue, and the words that state the answer. Code looks whether these words are really there. If they are not, the agent hears why and tries again.
3. **Collect.** The same fact often stands in several filings. One agent for each chunk looks for the others, and the verifier checks them in the same way. A solver may cite any of them.
4. **Bridge.** An agent searches the other companies for a fact that connects to the answer, such as the same date or the same state.
5. **Extend.** An agent writes two more clues and a new question about the company that the bridge leads to. Then come verify and collect once more.
6. **Package and try.** Code writes a Harbor task with the filings of all 15 companies and a search command. The reference solution has to pass, and an empty answer and the answer of the first half have to fail. Then a solver tries it four times.

The task is graded by [code](grade.py). The answer has to be right, and one of the cited chunks has to contain it. How much of the evidence was found, and how much of what was cited is evidence, is measured beside it.

## What comes from the source, and what is ours

`sec/` is `agentic_search_data_gen/domains/sec/` in Chroma's code, and "the report" is the page above.

| Step | Where | Here |
| --- | --- | --- |
| 20 companies to start from | `sec/seeds.txt` | 15 of them are the corpus, and 4 of these are items. For the other five we found no annual report of 2025 in our source, or could not tell which company is meant. |
| Filings of 2025 in chunks of 512 tokens, without damaged, tiny and mostly tabular ones | `sec/index.py` | The same rules in [`index.py`](index.py), on a published copy of the filings instead of sec.gov. Only annual, quarterly and current reports. Press releases are included, because a current report says little without them. |
| Search by meaning and by words, with a reranker | `sec/explore.py` | [One command](tool/filings.py) that counts words and matches patterns. It needs no service, and the solver gets the same one. |
| Explore, with at most 20 calls | `sec/explore.py` | The same start and an adapted prompt. The limits on calls are in the prompts and are not enforced. |
| Verify by quotes: two thirds of them have to be found, and all those of the answer, in three tries | `sec/verify.py`, `core/utils.py` | The same rule. The source drops a task that fails; here the agent gets three attempts, which is **ours**. |
| Collect and verify | `sec/collect.py`, `sec/verify.py` | The same. |
| One extension by a bridge to another company | `sec/extend.py` | The same, and we collect again after it, as the report describes and the code does not. `extensions=2` adds a third company; this was not tried. |
| Final answer found, recall and precision of the chunks | the report, "Task Definition & Evaluation" | Measured. That the task passes with a right answer and a chunk that contains it is **ours**, because the source's model returns only chunks. |
| | | **Ours:** code refuses clues that name a company, an exact year or an answer, and an answer that no chunk states word for word. Also the Harbor task, its three gates, and the solver's trials, which are for information and reject nothing. |

## What one run made

On 29 December 2026 on Sail, with GLM 5.4 as the author, GPT-6.2 Sol as the verifier and DeepSeek V4.1 Flash as the solver, all four items were done. It took 23 minutes, three items at a time, and 10 to 13 minutes for each. It cost about $3.90: $3.05 for the author, $0.43 for the verifier, and about $0.45 for the solver and the sandboxes, which is an estimate.

| Item | Leads to | Because of | Question | Answer | Solver |
| --- | --- | --- | --- | --- | --- |
| `aptiv` | Zura Bio | 155 million, in euros and in dollars | When did the new finance chief take over? | July 7, 2025 | 4 of 4 |
| `encompass-health` | Getty Realty | the same state | When was the purchase of twelve stores completed? | October 1, 2025 | 4 of 4 |
| `getty-realty` | Liberty Broadband | $25 million | Which city's equipment serves most fiber locations of the video business? | Anchorage | 4 of 4 |
| `rockwell-automation` | Aptiv | the same day | How large was the term loan? | $600 million | 4 of 4 |

An agent wrote clues or a bridge twelve times, and eleven of these passed at the first attempt. The other one had an exact year in a clue. The verifier turned down 2 of 63 collected chunks. On average, the solver found 83 to 100% of the evidence, and 89 to 100% of what it cited was evidence.

With Claude Opus 5.6 as the author, the provider refused the step that collects further evidence, so this example uses another author.

## What to know about the tasks

- **They are easy.** A small model solved every one. Chroma indexed 7,264 filings of 1,707 companies. With 15 companies, a solver can guess one from the clues and the list of tickers, and in this run it did.
- **The second half can be searched without the first**, because its clues describe the second company. The published method has this too. The author also left in amounts such as "about $440 million", which a solver finds with one search.
- **A bridge can be a coincidence**, such as two amounts that are the same. The connection is true, but no analyst would have asked for it.
- **The clues are long and read like riddles.** The prompt asks for at most three sentences, and the author fills them.
- The verifier reads whether a chunk supports a clue. Nobody checks that the clues fit only one company.

## Add a company

If it is in [`companies.json`](companies.json), copy a folder in `items/` and change its `company.json`. `seed` decides the random start, so another seed gives another task about the same company.

For a new one, add its name and its SEC number (`cik`) to `companies.json` with an empty `sha256`, and run `uv run index.py` again. It prints the hash to write there. The filings have to include an annual report of 2025.

## Licences

- The [prompts](prompts/README.md) are adapted from Chroma's code, Apache License 2.0.
- The filings are not in this repository. `index.py` downloads them from the [KL3M data](https://huggingface.co/alea-institute) of the ALEA Institute, which publishes them and its tokenizer under CC BY 4.0. The companies wrote the texts, and finished tasks contain them. Look at both licences before you pass a task on.
