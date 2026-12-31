# Notes on Filing research

The details behind [the overview](README.md).

## The steps

What [the picture](README.md#how-it-works) leaves out:

- **Clues.** Code draws the kind of answer, and up to fourteen random chunks of the company's filings to start from. Each clue rests on one chunk.
- **Search.** Code searches all filings, as the solver will, with the question and with each sentence of the clues. None may find the answer or the clue's own chunk among the first ten hits.
- **Quotes.** The verifier copies out the words that prove a clue, state the answer, or contradict a clue. Code looks whether these words are really there.
- **More evidence.** A solver may cite any chunk that the verifier confirmed, so the author looks for others that state the same fact. For the answer, code searches too. The verifier checks what was found. If one contradicts a clue, for example because the fact changed later in the year, the clues are written again.
- **The second company** shares a fact with the answer, such as the same date or the same state. If a filing contradicts this bridge, the clues about the second company are made again too, since another bridge might lead to a different one.
- **The task** has the filings of all 43 companies and a search command. The reference solution has to pass. An empty answer has to fail, and so has the answer of the first half with the right chunks.

[Code](grade.py) grades the task. The answer has to be right, in any usual form, and one of the cited chunks has to state it, as the verifier confirmed.

- A draft is refused if code could compare its answer only in part, such as "early 2026".
- Of two places with one name, code tells apart only those in different states of the U.S.: "Dublin, Ohio" passes for "Dublin, Ireland".
- How much of the evidence was found, and how much of what was cited is evidence, is measured but does not change the reward.

## Where we differ from the source

These are the main differences from Chroma's [page](https://www.trychroma.com/research/context-1) and [code](https://github.com/chroma-core/context-1-data-gen/tree/0685d48a2bb864972f5968a4d30fd44a47c3b554). We did not compare the results.

| In the source | Here |
| --- | --- |
| 1,707 companies, 20 of them listed in the code | 43: 15 of the 20, and 28 that we chose from the same trades |
| Filings from sec.gov, cut item by item | A published copy, cut as a whole: annual, quarterly and current reports with their press releases |
| Search by meaning and by words, with a reranker | [One command](tool/filings.py) that counts words and matches patterns, the same for authors and solver |
| Claude Sonnet 4.5 writes, and Claude Opus 4.5 verifies | Other models, and the verifier is of another family than the author |
| At most 20 turns to explore | The same, but only the prompt says so |
| Clues should need "at least a few search attempts" | Code tests this, with one search for each sentence |
| A task whose quotes are not found is dropped | The agent gets five attempts |
| | Words that contradict a clue have it written again, twice at most |
| Up to two bridges to another company | One; `extensions=2` was not tried |
| The model returns chunks, and their recall and precision count | It also returns an answer, and the reward depends on that |

Ours are also the rule that clues name no company of the task, no year and no answer, the Harbor task with its gates, and the solver's trials, which reject nothing.

## What one run made

On 2026-12-29 we ran four items on Sail, with GLM 5.4 as the author, GPT-6.2 Sol as the verifier and DeepSeek V4.1 Flash as the solver. **All four became tasks,** in 21 to 29 minutes each, for $5.48 and an estimated $0.15 a task for solver and sandboxes. The solver was right in all 16 trials. The verifier turned down 7 of the 79 collected chunks.

| Item | Second company, and the connection | Question about it | Answer |
| --- | --- | --- | --- |
| Aptiv | Zura Bio: a limit of €155 million here, of $155 million there | On what date did the new finance chief start? | July 7, 2025 |
| Encompass Health | Acadia Healthcare: a new hospital in the same state | On what date was the new finance chief to start? | October 27, 2025 |
| Getty Realty | KeyCorp: an interest rate of 5.76% in both | In which other city did it own two buildings? | Brooklyn, Ohio |
| Rockwell Automation | Aptiv: a meeting for investors, on the day of a new credit agreement here | What face value of bonds did it pay off in the summer? | $148 million |

The five runs with the default models, all on Getty Realty, are in [the overview](README.md#run-it). They differ in cost mostly by how often the verifier was asked. With Claude Opus 5.6 as the author, the provider refused the step that collects further evidence, and the default author did it.

- **An easy task is kept too,** here and in the source. Only the prompt asks for a challenging question.
- **The first half can be skipped,** because the clues of the second half describe the second company on their own.
- **Clues can be wrong.** In the Aptiv task, half a sentence puts the resignation of a finance chief at the wrong company.
- **They read like riddles.** Most connections are coincidences, and the ban on obvious words leads to phrases such as "walk-in outlets" for bank branches.

## Add a company

Add its name and its SEC number (`cik`) to [`companies.json`](companies.json) with an empty `sha256`, and run `uv run index.py` again. It prints the hash to write there. The filings have to include an annual report of 2025. Then copy a file in `items/`, change it, and add it to [`inputs.json`](inputs.json).

## Licences

- The [prompts](prompts/README.md) are adapted from Chroma's code, Apache License 2.0.
- The filings are not in this repository. `index.py` downloads them from the [KL3M data](https://huggingface.co/alea-institute) of the ALEA Institute, which publishes them and its tokenizer under CC BY 4.0. The companies wrote the texts, and finished tasks contain them. Look at both licences before you pass a task on.
