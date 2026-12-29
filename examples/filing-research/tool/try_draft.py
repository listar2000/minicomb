"""Try whether one search with the author's own words finds what the solver should have to look for.

    cd /reading && python3 -m tool.try_draft /workspace/hop-1/clues.json

It searches the filings of all companies, as the solver will, with the question and with each sentence of the clues. No
chunk of the company that has the words of the answer may be among the first hits, and for a sentence of the clues, no
chunk of the draft either. The pipeline's check runs the same.
"""

import json
import re
import sys
import unicodedata
from pathlib import Path

from tool.filings import ranked

EVERYONE = Path(__file__).resolve().parent.parent / "everyone" / "all.jsonl"
FIRST = 10
"""How many hits a search shows the solver."""


def main():
    chunks = [json.loads(line) for line in EVERYONE.open(encoding="utf-8")]
    found = found_at_once(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")), chunks)
    print("\n".join(found) or f"fine: no sentence finds its chunk among the first {FIRST} hits")


def found_at_once(draft, chunks):
    """What to say about each sentence that finds its chunk. `draft` holds clues and a question, or a bridge."""
    ids = {item["chunk_id"] for item in draft.get("supporting_items", [draft])}
    texts = sentences(draft.get("clue") or draft["clues"])
    sought = [ids] * len(texts)
    if "question" in draft:
        companies = {company(chunk) for chunk in chunks if chunk["id"] in ids}
        stating = {c["id"] for c in chunks if company(c) in companies and states(c["text"], draft["truth"])}
        texts.append(draft["question"])
        sought = [ids | stating] * len(sought) + [stating]
    problems = []
    for text, wanted, hits in zip(texts, sought, ranked(chunks, texts), strict=True):
        place = next((n for n, chunk in enumerate(hits[:FIRST], 1) if chunk["id"] in wanted), None)
        if place:
            problems.append(f"a search with these words finds chunk {hits[place - 1]['id']} as hit {place}: {text!r}")
    return problems


def states(text, truth):
    """Whether `text` has the truth as words of its own, so that `7` is not found in `2027`."""
    return bool(re.search(rf"(?<![\w.]){re.escape(plain(truth))}(?!\w|\.\d)", plain(text)))


def plain(text):
    """Without what does not matter for a comparison: case, white space, and most signs."""
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub("[\u2018-\u201b\u2032]", "'", text)
    text = re.sub("[\u2010-\u2014]", "-", text)
    return " ".join(re.sub(r"[^\w\s'.%-]", "", text).split())


def company(chunk):
    return chunk["text"].split("\n", 1)[0]


def sentences(text):
    return [sentence for sentence in re.split(r"(?<=[.?!])\s+", text) if len(sentence.split()) > 3]


if __name__ == "__main__":
    main()
