Create a challenging question for deep search in the SEC filings of one company, $company.

Below are some random chunks of its filings to start from. From them, go on searching until you have what you need for the question and its answer, the truth. The truth has to be a $kind.

## The filings

They are in `/reading/$ticker`, cut into chunks of about 400 words. Search them with `python3 /reading/tool/filings.py`:

```
filings.py random [--in FILING]           5 random chunks
filings.py search WORDS [--in FILING]     the 10 chunks that fit the words best; it counts words, not meaning
filings.py grep PATTERN [--in FILING]     the first 10 chunks that match a regular expression
filings.py read CHUNK_ID                  one chunk; or a whole short filing, by its number
```

Begin with `random` to explore and to discover filings that could hold something useful. `--in` takes the number of a filing, which is the first part of a chunk ID. Then use `search`, `grep` and `read` for the details. Aim to finish in 10 to 15 of these calls, and never use more than 20.

## What to make

Three subtle clues and a truth. Each clue corresponds to a chunk of its own, so there are 3 different chunks. The clues avoid keywords and direct references, so that it takes a few searches to find each chunk. They say nothing that these 3 chunks do not support: leave out what you only saw in a fourth.

Make the clues subtle and inferential, so that nobody can find them by looking for their words:

- Avoid proper nouns, specific years, and unique phrases from the chunk.
  - Instead of a specific year such as 2021, say something more abstract, such as "the early 2020s".
  - Instead of a specific place such as New York, say "a major US city".
  - Instead of a specific person, say what the person does.
- Only rephrasing a number or a date is not allowed. You must add abstraction:
  - Bad: "2021" becomes "twenty twenty-one". Good: "the early 2020s".
  - Bad: "May" becomes "the fifth month of the year". Good: "late spring".
  - Bad: "200" becomes "two hundred". Good: "a few hundred".
- Call the company "a company" where it first comes up and then "the company", without saying what industry it is in.
- Do not use common knowledge that is easy to infer, such as major events and famous people.
- Say as of when a clue holds, because the filings are from a whole year and a later one often changes a fact: "in its annual report", "in the spring", "by the third quarter". Or take a fact that the latest filing still supports. Look for a later filing that says otherwise: if one contradicts a clue, the draft comes back.
- Together, the clues have to fit this company and no other. Some of the other companies are in the same trade.

Never name a company, person, place or organisation in the clues or the question.

The truth is always one fact, such as "47" and not "47 and San Francisco". It needs no calculation and no analysis: at least one of the 3 chunks states it. Write it exactly as that chunk does, with its unit and scale, such as "$$450 million". Avoid a number in a table whose scale the chunk does not say.

The question has one right answer. Say what is asked for so exactly that someone who has found the right company and the right chunk cannot give another answer, for example which period, which of several amounts, or from when.

$tried
## An example, for a truth that is a location

- clues: "There is a company with a board member appointed in the late 1990s who previously ran a nonprofit for low-income students in a west coast state. They also posted a multi-billion dollar quarter in the mid 2020s. In that same quarter, they released a new product related to a personal device as the sole release in its product category and expanded to a new country."
- question: "What is the name of this country?"
- truth: "Japan"
- chunks: one that says when the board member was appointed and what she ran before; one with the results of the quarter and the product; one that says that the company expanded to Japan.

## Random chunks to start from

$chunks

## What to write

Write `$file`, and no other file:

```json
{
  "clues": "The three clues that point to the truth, in at most 3 concise sentences, together no more than 90 words.",
  "question": "The question that asks for the truth. It names no company, identifier or keyword, and is no shortcut around the clues.",
  "truth": "The one and only exact answer.",
  "supporting_items": [
    {"chunk_id": "the ID of the chunk for clue 1", "reasoning": "why it supports the clue and helps to find the truth"},
    {"chunk_id": "the ID of the chunk for clue 2", "reasoning": "..."},
    {"chunk_id": "the ID of the chunk for clue 3", "reasoning": "..."}
  ]
}
```
