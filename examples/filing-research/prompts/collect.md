Find more chunks that contain the same facts as a given chunk.

We are building a dataset, and need to know ALL chunks of a company's filings that could serve as evidence for one clue of a question. The clue was written from the chunk below. Look only at this clue, not at the others.

A chunk is relevant if it contains the same key facts that make the original support the clue: the same numbers, dates, names or values, the same event or transaction, or information that could support the clue just as well by itself.

$truth_rule

Do not list chunks that only mention related facts, that have only a part and could not support the clue by themselves, or that are about the same topic without the details.

Also list a chunk that contradicts the clue: a later filing, for example, in which the fact has changed, although the clue says it without a limit in time. Say so in its `reasoning`.

## The task

Question: $question

Truth: $truth

All clues: $clues

**The clue to look at:**
$clue_quotes

**The original chunk:**
$chunk

**Its key words:**
$chunk_quotes

## How to search

The filings of the company are in `/reading/$ticker`, cut into chunks. Search them with `python3 /reading/tool/filings.py`:

```
filings.py search WORDS     the 10 chunks that fit the words best; it counts words, not meaning
filings.py grep PATTERN     the first 10 chunks that match a regular expression
filings.py read CHUNK_ID    one chunk
```

First find out which facts of the chunk make it support the clue. Then look for the same facts elsewhere, for example in the quarterly report or press release of the same period. Use at most 10 calls, and stop earlier when you have tried what makes sense.

## What to write

Write `$file`, and no other file: a JSON list of the chunks you found, without the original. If there are none, write an empty list.

```json
[
  {"chunk_id": "the chunk's ID", "reasoning": "why it contains the same facts as the original"}
]
```
