# Notes on Filing research

For a reader who wants more than [the overview](README.md): each step, where we differ from the source, the results of our runs, how to add a company, and licences.

## The steps

1. **[Explore](pipeline.py).** Code draws what kind of answer is wanted, and up to fourteen random chunks of the company's filings. An agent starts from these, searches on, and writes three clues, a question and its answer, with one chunk of the filings for each clue.
2. **[Search](checks.py).** Code searches all filings, as the solver will, with the question and with each sentence of the clues. If this finds the answer or the clue's own chunk among the first ten hits, the agent hears which sentence did it and tries again. It can run the same test itself.
3. **[Verify](evidence.py).** For each chunk, a model of another family copies out the words that prove a clue, those that state the answer, and those that contradict a clue. Code looks whether these words are really there.
4. **Collect.** The same fact often stands in several filings. In [`collect_one`](evidence.py), an agent looks for other chunks that state it. If the original states the answer, code also searches for its words. The verifier checks what both found. A solver may cite any of them. If one contradicts a clue, for example because the fact changed later in the year, the clues are written again.
5. **Bridge.** An agent searches the other companies for a fact that connects to the answer, such as the same date or the same state.
6. **Extend.** An agent writes two more clues and a new question about the company that the bridge leads to. The same checks and search for evidence apply to both. If a filing contradicts the bridge, [`add_hop`](pipeline.py) asks for a new bridge and new clues, since the bridge might lead to a different company.
7. **Package and try.** [`package`](harbor_task.py) writes a Harbor task with the filings of all 43 companies and a search command. The reference solution has to pass. An empty answer has to fail, and so has the answer of the first half with the right chunks. Then a solver tries it four times.

The task is graded by [code](grade.py). The answer has to be right, in any usual form, and one of the cited chunks has to state it, as the verifier confirmed. So code refuses a draft with an answer that it could compare only in part, such as "early 2026". Of two places with one name, code tells apart only those in different states of the U.S.: "Dublin, Ohio" passes for "Dublin, Ireland". How much of the evidence was found, and how much of what was cited is evidence, is measured beside it.

## Where we differ from the source

The source is Chroma's [page about Context-1](https://www.trychroma.com/research/context-1) and [its code](https://github.com/chroma-core/context-1-data-gen/tree/0685d48a2bb864972f5968a4d30fd44a47c3b554). These are the main differences. We did not compare the results with Chroma's.

| In the source | Here |
| --- | --- |
| 1,707 companies, 20 of them listed in the code | 43: 15 of the 20, and 28 that we chose from the same trades |
| Filings from sec.gov, cut item by item | A published copy, cut as a whole: annual, quarterly and current reports with their press releases |
| Search by meaning and by words, with a reranker | [One command](tool/filings.py) that counts words and matches patterns, the same for authors and solver |
| Claude Sonnet 4.5 writes, and Claude Opus 4.5 verifies | Other models, and the verifier is of another family than the author |
| At most 20 turns to explore | The prompt names this limit, and nothing enforces it |
| Clues should need "at least a few search attempts" | Code tests this, with one search for each sentence |
| A task whose quotes are not found is dropped | The agent gets five attempts |
| | The verifier also looks for words that contradict a clue, and such a clue is written again, twice at most |
| Up to two bridges to another company | One; `extensions=2` was not tried |
| The model returns chunks, and their recall and precision count | It also returns an answer, and the reward depends on that |

Ours are also the rules that clues name no company of the task, no year and no answer, the Harbor task with its gates, and the solver's trials, which reject nothing.

## What one run made

On 29 December 2026 we ran four items on Sail, with GLM 5.4 as the author, GPT-6.2 Sol as the verifier and DeepSeek V4.1 Flash as the solver. **All four became tasks,** in 21 to 29 minutes each, for $5.48 and an estimated $0.15 a task for solver and sandboxes. The solver was right in all 16 trials. The verifier turned down 7 of the 79 collected chunks.

| Item | Second company, and the connection | Question about it | Answer |
| --- | --- | --- | --- |
| Aptiv | Zura Bio: a limit of €155 million here, of $155 million there | On what date did the new finance chief start? | July 7, 2025 |
| Encompass Health | Acadia Healthcare: a new hospital in the same state | On what date was the new finance chief to start? | October 27, 2025 |
| Getty Realty | KeyCorp: an interest rate of 5.76% in both | In which other city did it own two buildings? | Brooklyn, Ohio |
| Rockwell Automation | Aptiv: a meeting for investors, on the day of a new credit agreement here | What face value of bonds did it pay off in the summer? | $148 million |

With the default models, we ran only Getty Realty, four times. Each took 8 to 12 minutes and $0.85 to $2.30, and the solver passed all tries. Most of the difference in cost is how often the verifier was asked.

With Claude Opus 5.6 as the author, the provider refused the step that collects further evidence. The default author did it.

What to know about these tasks:

- **They are easy.** Nothing in the process asks for difficulty or measures it, here or in the source.
- **The first half can be skipped,** because the clues of the second half describe the second company on their own.
- **Clues can be wrong.** Code tests that the verifier's quotes exist, not that they cover the whole clue. In the Aptiv task, half a sentence puts the resignation of a finance chief at the wrong company.
- **They read like riddles.** Most connections are coincidences, and the ban on obvious words leads to phrases such as "walk-in outlets" for bank branches.
- **Nobody checks that the clues fit only one company.**

## Add a company

If it is in [`companies.json`](companies.json), copy a file in `items/`, change it, and add it to [`inputs.json`](inputs.json). `seed` decides the random start, so another seed gives another task about the same company.

For a new one, add its name and its SEC number (`cik`) to `companies.json` with an empty `sha256`, and run `uv run index.py` again. It prints the hash to write there. The filings have to include an annual report of 2025.

## Licences

- The [prompts](prompts/README.md) are adapted from Chroma's code, Apache License 2.0.
- The filings are not in this repository. `index.py` downloads them from the [KL3M data](https://huggingface.co/alea-institute) of the ALEA Institute, which publishes them and its tokenizer under CC BY 4.0. The companies wrote the texts, and finished tasks contain them. Look at both licences before you pass a task on.
