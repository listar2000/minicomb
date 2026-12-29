# Questions that lead through the filings of two companies

This pipeline takes a listed company and writes a research task about its reports to the U.S. Securities and Exchange Commission (SEC). The solver gets clues that name nobody. It has to find the company they describe, take one fact from its filings, use it to find a second company, and answer a question about that one with a place, a number or a date.

The process is the one that Chroma published in March 2026 for the search tasks that its model [Context-1](https://www.trychroma.com/research/context-1) is trained and tested on, with [open code](https://github.com/chroma-core/context-1-data-gen/tree/0685d48a2bb864972f5968a4d30fd44a47c3b554). This example follows the part on SEC filings. Its results were not compared with Chroma's.

## Run it

From this folder, with a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and a [Sail](https://sailresearch.com) account:

```sh
uv run index.py        # once, about six minutes: downloads the filings into corpus/
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:research items/ --out runs/first
minicomb show runs/first
```

Each finished task is in `runs/first/results/<item>/task/`, and `research.json` beside it has the chain with its evidence. The settings are in [`minicomb.toml`](minicomb.toml). To try another author, change `[agent.default]`. Docker and Modal work too if you change `[sandbox.default]` and `[trials.options]`, but only Sail was tried.

## How it works

1. **Explore.** Code draws what kind of answer is wanted, and up to fourteen random chunks of the company's filings. An agent starts from these, searches on, and writes three clues, a question and its answer, with one chunk of the filings for each clue.
2. **Search.** Code searches all filings, as the solver will, with the question and with each sentence of the clues. If this finds the answer or the clue's own chunk among the first ten hits, the agent hears which sentence did it and tries again. It can run the same test itself.
3. **Verify.** For each chunk, a model of another family copies out the words that prove a clue, those that state the answer, and those that contradict a clue. Code looks whether these words are really there.
4. **Collect.** The same fact often stands in several filings. One agent for each chunk looks for the others, and the verifier checks them in the same way. A solver may cite any of them. If one contradicts a clue, for example because the fact changed later in the year, the clues are written again.
5. **Bridge.** An agent searches the other companies for a fact that connects to the answer, such as the same date or the same state.
6. **Extend.** An agent writes two more clues and a new question about the company that the bridge leads to. The bridge and the new clues are searched, verified and collected in the same way.
7. **Package and try.** Code writes a Harbor task with the filings of all 43 companies and a search command. The reference solution has to pass. An empty answer has to fail, and so has the answer of the first half with the right chunks. Then a solver tries it four times.

The task is graded by [code](grade.py). The answer has to be right, in any usual form, and one of the cited chunks has to state it, as the verifier confirmed. So code refuses a draft with an answer that it could compare only in part, such as "early 2026". Of two places with one name, code tells apart only those in different states of the U.S.: "Dublin, Ohio" passes for "Dublin, Ireland". How much of the evidence was found, and how much of what was cited is evidence, is measured beside it.

## What comes from the source, and what is ours

`sec/` is `agentic_search_data_gen/domains/sec/` in Chroma's code, and "the report" is the page above.

| Step | Where | Here |
| --- | --- | --- |
| Companies: 1,707 at random, 20 of them listed | the report, `sec/seeds.txt` | Changed. 15 of the 20, of which 4 are items, and 28 that we chose from the same trades. USOI, INRE, KGKG, SSEA and OTSA are missing: no annual report of 2025 in our source, or not clear which company is meant. |
| Filings of 2025 in chunks of 512 tokens, without damaged, tiny and mostly tabular ones | `sec/index.py` | Changed: from a published copy instead of sec.gov, only annual, quarterly and current reports, with their press releases. Table rows make a chunk tabular, not white space, and a report is cut as a whole, not item by item. |
| Search by meaning and by words, with a reranker | `sec/explore.py` | Changed: [one command](tool/filings.py) that counts words and matches patterns, the same for authors and solver. |
| Claude Sonnet 4.5 writes, Claude Opus 4.5 verifies | `sec/__main__.py` | Changed: other models, see below. The verifier is of another family than the author. |
| Explore, in at most 20 turns; the clues should "require at least a few search attempts" for each chunk | `sec/explore.py`, `sec/prompts.py` | The same start and an adapted prompt, which names the limit, but nothing enforces it. That code tests this, with one search for each sentence, is **ours**. |
| Verify by quotes: two thirds of them have to be found, and all those of the answer, in three tries | `sec/verify.py`, `core/utils.py` | The same rule, with a stricter comparison. The source drops a task that fails; that the agent gets five attempts is **ours**, and so is the question for words that contradict a clue. |
| Collect and verify | `sec/collect.py`, `sec/verify.py` | The same. **Ours:** the verifier also looks at the chunks that merely have the words of the answer, and a contradicted clue is written again, twice at most. |
| Extend by a bridge to another company: one by default, up to two in the report | `sec/extend.py` | One; `extensions=2` was not tried. We collect again after it, as the report describes and the code does not. |
| Final answer found, recall and precision of the chunks | the report, "Task Definition & Evaluation" | The same, without the recall of all that the solver saw. The source's model returns only chunks. The answer and the reward are **ours**. |
| | | **Ours:** code refuses clues that name one of the task's companies, or have a year such as 2024 or an answer. The second answer must not stand in the chunk of the bridge. Also the Harbor task, its gates, and the solver's trials, which are for information and reject nothing. |

## What one run made

On 29 December 2026 we ran the four items on Sail. GLM 5.4 was the author, GPT-6.2 Sol the verifier and DeepSeek V4.1 Flash the solver. **Three of the four tasks were finished.** The fourth, Rockwell Automation, stopped in the middle because our account for the models had reached its spending limit, so it says nothing about the pipeline.

| Item | Second company, and the connection | Question about it | Answer | Time |
| --- | --- | --- | --- | --- |
| Aptiv | Zura Bio: a limit of €155 million here, of $155 million there | On what date did the new finance chief start? | July 7, 2025 | 21 min |
| Encompass Health | Acadia Healthcare: a new hospital in the same state | On what date was the new finance chief to start? | October 27, 2025 | 29 min |
| Getty Realty | KeyCorp: an interest rate of 5.76% in both | In which other city did it own two buildings? | Brooklyn, Ohio | 26 min |

- **Cost:** $4.19 for the three, of which $3.80 for the author and $0.40 for the verifier. Solver and sandboxes were not reported; we estimate them at $0.15 a task.
- **Attempts:** the nine drafts needed eleven attempts. Both repeats were for a year in the text. No clue was contradicted, so none had to be written again for that.
- **Verifier:** it accepted every draft that reached it, in this run and in the ones before. It turned down 4 of the 56 collected chunks. Chroma found that people agreed with its verifier on 93 of 100 tasks; we did not test ours.
- **Solver:** right in all 12 trials, after 11 to 31 commands and 49 to 112 seconds. It found 96% of the evidence, and 95% of what it cited was evidence.

The run was made before the last repairs of the grader and the checks. We applied both to what it had made: all three tasks pass, and the solver gets the same rewards.

With Claude Opus 5.6 as the author, the provider refused the step that collects further evidence, so this example uses another author.

## What to know about the tasks

- **They are still easy.** Nothing in the process asks for difficulty or measures it, here or in the source.
- **The first half can be skipped.** The clues of the second half describe the second company on their own. In 1 of the 12 trials the solver had the last answer before the first.
- **Companies can be listed.** Each chunk names its company, as in the source. In 6 of the 12 trials the solver printed the names with a few lines of Python.
- **Clues can be wrong.** Code tests that the verifier's quotes exist, not that they cover the whole clue. In the Aptiv task, half a sentence puts the resignation of a finance chief at the wrong company. The verifier quoted nothing for it, and the draft passed. Two bridges leave out what a number refers to: 5.76% was the rate of KeyCorp's advances from one lender, not of all its long-term debt, and the $155 million do not include sales milestones.
- **They read like riddles.** Most connections are coincidences, and the ban on obvious words leads to phrases such as "walk-in outlets" for bank branches.
- **Nobody checks that the clues fit only one company.**

## Add a company

If it is in [`companies.json`](companies.json), copy a folder in `items/` and change its `company.json`. `seed` decides the random start, so another seed gives another task about the same company.

For a new one, add its name and its SEC number (`cik`) to `companies.json` with an empty `sha256`, and run `uv run index.py` again. It prints the hash to write there. The filings have to include an annual report of 2025.

## Licences

- The [prompts](prompts/README.md) are adapted from Chroma's code, Apache License 2.0.
- The filings are not in this repository. `index.py` downloads them from the [KL3M data](https://huggingface.co/alea-institute) of the ALEA Institute, which publishes them and its tokenizer under CC BY 4.0. The companies wrote the texts, and finished tasks contain them. Look at both licences before you pass a task on.
