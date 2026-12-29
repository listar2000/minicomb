#!/usr/bin/env python3
"""Search the filings of listed companies, which are cut into chunks of about 400 words.

    filings list                              each company's filings, and how many chunks each has
    filings search WORDS [--in PLACE]         the 10 chunks that fit the words best (BM25: words count, not meaning)
    filings grep PATTERN [--in PLACE]         the first 10 chunks that match a regular expression, in any case
    filings random [--in PLACE]               5 random chunks
    filings read PLACE                        a chunk by its ID, or a filing by its number if it is short

PLACE is a company's ticker, the number of a filing, or the ID of a chunk, which is the filing's number and its place.
"""

import argparse
import json
import math
import random
import re
import signal
import sys
from collections import Counter
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent
"""Each folder beside this program's own is a company, named by its ticker, with its `chunks.jsonl`."""
SHORT_FILING = 20


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("list", "search", "grep", "random", "read"))
    parser.add_argument("what", nargs="*")
    parser.add_argument("--in", dest="place")
    given = parser.parse_args()
    what = " ".join(given.what)
    if given.command in ("search", "grep", "read") and not what:
        parser.error(f"{given.command} needs something to look for")
    chunks = load(what if given.command == "read" else given.place)
    if given.command == "list":
        return overview(chunks)
    if given.command == "search":
        chunks = search(chunks, what)
    elif given.command == "grep":
        try:
            pattern = re.compile(what, re.IGNORECASE)
        except re.error as error:
            sys.exit(f"not a regular expression: {error}")
        found = [chunk for chunk in chunks if pattern.search(chunk["text"])]
        print(f"{len(found)} chunks match" + (", here are the first 10" if len(found) > 10 else ""))
        chunks = found[:10]
    elif given.command == "random":
        chunks = random.sample(chunks, min(5, len(chunks)))
    elif len(chunks) > SHORT_FILING:
        sys.exit(f"{what} has {len(chunks)} chunks, too many to read at once; search in it, or read chunks by their ID")
    for chunk in chunks:
        print(f"\n---- Chunk ID: {chunk['id']} | Ticker: {chunk['ticker']} ----\n{chunk['text']}")
    if not chunks:
        print("nothing found")


def load(place=None):
    """The chunks of all companies, or those of one company or filing, or one chunk."""
    chunks = []
    for path in sorted(FOLDER.glob("*/chunks.jsonl")):
        ticker = path.parent.name
        chunks += [json.loads(line) | {"ticker": ticker} for line in path.open(encoding="utf-8")]
    if place:
        chunks = [chunk for chunk in chunks if place in (chunk["ticker"], chunk["id"], chunk["id"].split("_")[0])]
        if not chunks:
            sys.exit(f"there is no company, filing or chunk {place!r}; `list` shows what there is")
    return chunks


def overview(chunks):
    """Each filing on one line, below its company."""
    company = ""
    for (ticker, filing), number in Counter((chunk["ticker"], chunk["id"].split("_")[0]) for chunk in chunks).items():
        first = next(chunk["text"] for chunk in chunks if chunk["id"].startswith(f"{filing}_"))
        name, filed, form = (line.split(": ", 1)[1] for line in first.splitlines()[:3])
        if ticker != company:
            print(f"\n{ticker}: {name}")
        company = ticker
        print(f"  {filing}  {filed}  {form.split(',')[0]:6} {number:4} chunks")


def search(chunks, query, most=10):
    """BM25 with its usual constants."""
    texts = [Counter(words(chunk["text"])) for chunk in chunks]
    lengths = [text.total() for text in texts]
    average = sum(lengths) / len(lengths)
    scores = [0.0] * len(chunks)
    for word in set(words(query)):
        having = sum(word in text for text in texts)
        weight = math.log(1 + (len(texts) - having + 0.5) / (having + 0.5))
        for n, text in enumerate(texts):
            if count := text[word]:
                scores[n] += weight * count * 2.2 / (count + 1.2 * (0.25 + 0.75 * lengths[n] / average))
    best = sorted(range(len(chunks)), key=lambda n: -scores[n])[:most]
    return [chunks[n] for n in best if scores[n] > 0]


def words(text):
    """Lower-case words without the endings that change with number and tense, and numbers as they are written."""
    return [
        re.sub(r"(?<=[a-z]{3})(ing|ed|es|s)$", "", word) for word in re.findall(r"[a-z]+|\d[\d,.]*\d|\d", text.lower())
    ]


if __name__ == "__main__":
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)  # So that `filings list | head` ends without an error.
    main()
