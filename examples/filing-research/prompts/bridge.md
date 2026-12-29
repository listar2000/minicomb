Find a bridge between two companies in their SEC filings.

There is a question about one company, with its clues and its answer. Find a chunk in the filings of a DIFFERENT company, which we call Company $letter, that connects to this answer in a meaningful way. Whoever solves the longer question must first find the earlier answer, and only then can find Company $letter.

## So far

$earlier

The chunk that states the answer:

$truth_chunk

## The filings

You have the filings of the other companies in `/reading`, one folder for each, cut into chunks. Search them all with `python3 /reading/tool/filings.py`:

```
filings.py search WORDS [--in FOLDER]     the 10 chunks that fit the words best; it counts words, not meaning
filings.py grep PATTERN [--in FOLDER]     the first 10 chunks that match a regular expression
filings.py read CHUNK_ID                  one chunk
```

1. Think about what the answer could connect to. A place may be where something else is or happens, a date the day of another event, a number the same amount of something else.
2. Search for such connections with `search` and `grep`.
3. Choose a chunk that establishes one. The connection must single out Company $letter among these companies: the same fact must not hold for another one too.

Aim to finish in 5 to 10 calls.

## The clue

The clue for the bridge MUST NOT reveal the earlier answer, or anything about the earlier company that the earlier clues do not say. Refer to it in an abstract way, so that one has to solve the earlier part first:

- If the answer is "Japan", say "that same country".
- If it is "December 2nd, 2025", say "on that same day".
- If it is "$$500 million", say "that same amount".

The solver sees this clue right after the earlier clues, but sees neither the earlier question nor its answer. So say exactly which thing in the clues you mean, by working the earlier question into the clue. For example, after clues about a company that expanded to a new country: "The country that the company expanded to is also where Company B has its headquarters." Do not say what industry Company $letter is in, do not name anything, and give no exact year.

Say as of when the connection holds, or take one that the latest filing still supports, because a later filing often changes a fact. If a later filing contradicts your clue, it comes back. Leave out figures from the chunk, or make them vague: "a few hundred" and not "200".

$tried
## What to write

Write `$file`, and no other file:

```json
{
  "clue": "The clue for the bridge, in 1 or 2 sentences.",
  "chunk_id": "the ID of the chunk that establishes the connection",
  "reasoning": "why this chunk connects the two companies"
}
```
