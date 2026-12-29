Extend a question about one company with a second part about another, Company $letter, in the SEC filings of $company.

## So far

$earlier

This clue leads from there to Company $letter:

> $bridge_clue

It rests on this chunk:

$bridge_chunk

## Your task

Find 2 chunks in the filings of Company $letter that lead to a new truth, which has to be a $kind. They are different from the chunk above, and each gives a clue of its own. At least one states the truth, which must not stand in the chunk above. Then write 2 clues, a question that asks for the truth, and the truth. The clue above is already there, so do not repeat it. Your clues say nothing that these 2 chunks do not support.

The filings are in `/reading/$ticker`, cut into chunks of about 400 words. Search them with `python3 /reading/tool/filings.py`:

```
filings.py random [--in FILING]           5 random chunks
filings.py search WORDS [--in FILING]     the 10 chunks that fit the words best; it counts words, not meaning
filings.py grep PATTERN [--in FILING]     the first 10 chunks that match a regular expression
filings.py read CHUNK_ID                  one chunk; or a whole short filing, by its number
```

Aim to finish in 10 to 15 calls.

## The clues

Make them subtle and inferential, so that nobody can find them by looking for their words:

- Avoid proper nouns, specific years, and unique phrases from the chunk. Say "the early 2020s" and not "2021", "a major US city" and not "New York", and what a person does and not the name.
- Only rephrasing a number or a date is not allowed. You must add abstraction: "200" becomes "a few hundred", not "two hundred", and "May" becomes "late spring", not "the fifth month".
- Call the company "Company $letter", without saying what industry it is in.
- Never name a company, person, place or organisation in the clues or the question.
- Say as of when a clue holds, because the filings are from a whole year and a later one often changes a fact: "in its annual report", "in the spring", "by the third quarter". Or take a fact that the latest filing still supports. Look for a later filing that says otherwise: if one contradicts a clue, the draft comes back.
- **The clues must not reveal the earlier answer or the fact behind the bridge.** The earlier answer can only be found from the earlier clues.

The truth is always one fact that needs no calculation and no analysis. Write it exactly as a chunk states it, with its unit and scale, such as "$$450 million". Avoid a number in a table whose scale the chunk does not say.

The question has one right answer. Say what is asked for so exactly that someone who has found the right company and the right chunk cannot give another answer, for example which period, which of several amounts, or from when.

$tried
## What to write

Write `$file`, and no other file:

```json
{
  "clues": "The 2 clues about Company $letter, in at most 2 concise sentences, together no more than 60 words.",
  "question": "The question that asks for the truth. It names no company, identifier or keyword, and is no shortcut around the clues.",
  "truth": "The one and only exact answer.",
  "supporting_items": [
    {"chunk_id": "the ID of the chunk for the first clue", "reasoning": "why it supports the clue and helps to find the truth"},
    {"chunk_id": "the ID of the chunk for the second clue", "reasoning": "..."}
  ]
}
```
