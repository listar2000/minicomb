Answer a question from the reports that $companies listed companies filed with the U.S. Securities and Exchange Commission (SEC) in 2025.

## The question

$clues

**$question**

The companies are not named on purpose. Work out from the filings which ones are meant, one after the other.

## The filings

The command `filings` searches them. They are annual, quarterly and current reports, with the press releases that were filed with these, cut into chunks of about 400 words. Each chunk has an ID.

```
filings list                          each company and its filings
filings search WORDS [--in PLACE]     the 10 chunks that fit the words best; it counts words, not meaning
filings grep PATTERN [--in PLACE]     the first 10 chunks that match a regular expression
filings read PLACE                    a chunk by its ID, or a short filing by its number
```

PLACE is a company's ticker, the number of a filing, or the ID of a chunk. The text is in `/opt/filings`, with a folder for each company, if you prefer your own tools.

## What to hand in

Write `/app/answer.json`:

```json
{"answer": "...", "chunks": ["...", "..."]}
```

- `answer`: $answer_format. Give one answer and nothing else.
- `chunks`: the IDs of the chunks that prove it. These are the ones that show which companies are meant and how the first leads to the next, and the one that states the answer. One chunk for each fact is enough. Leave out what you only looked at.

Your work passes if the answer is right and one of the chunks states it. We also measure how much of the evidence you found, and how much of what you list is evidence.
