#!/usr/bin/env python3
"""Search the filings of listed companies, which are cut into chunks of about 400 words.

    filings search WORDS [--in PLACE]         the 10 chunks that fit the words best (BM25: words count, not meaning)
    filings grep PATTERN [--in PLACE]         the first 10 chunks that match a regular expression, in any case
    filings random [--in PLACE]               5 random chunks
    filings read PLACE                        a chunk by its ID, or a filing by its number if it is short

PLACE is the number of a filing, the ID of a chunk, which is the filing's number and its place, or a folder of filings.
"""

import argparse
import functools
import json
import math
import random
import re
import signal
import sys
from collections import Counter
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent
"""Each folder beside this program's own holds filings, as a `chunks.jsonl`."""
SHORT_FILING = 20


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("search", "grep", "random", "read"))
    parser.add_argument("what", nargs="*")
    parser.add_argument("--in", dest="place")
    given = parser.parse_args()
    what = " ".join(given.what)
    if given.command != "random" and not what:
        parser.error(f"{given.command} needs something to look for")
    chunks = load(what if given.command == "read" else given.place)
    if given.command == "search":
        [chunks] = ranked(chunks, [what])
        chunks = chunks[:10]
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
        print(f"\n---- Chunk ID: {chunk['id']} ----\n{chunk['text']}")
    if not chunks:
        print("nothing found")


def load(place=None):
    """The chunks of all filings, or those of one folder or filing, or one chunk."""
    chunks = []
    for path in sorted(FOLDER.glob("*/chunks.jsonl")):
        found = map(json.loads, path.open(encoding="utf-8"))
        chunks += [c for c in found if place in (None, path.parent.name, c["id"], c["id"].split("_")[0])]
    if place and not chunks:
        sys.exit(f"there is no folder, filing or chunk {place!r}")
    return chunks


def ranked(chunks, queries):
    """For each query, the chunks that share a word with it, the best first. This is BM25 with its usual constants."""
    wanted = [set(words(query)) for query in queries]
    every = set().union(*wanted)
    texts, lengths = [], []
    for chunk in chunks:
        text = words(chunk["text"])
        lengths.append(len(text))
        texts.append(Counter(word for word in text if word in every))
    having = Counter(word for text in texts for word in text)
    average = sum(lengths) / len(lengths)
    results = []
    for query in wanted:
        scores = {}
        for n, text in enumerate(texts):
            for word in query & text.keys():
                weight = math.log(1 + (len(texts) - having[word] + 0.5) / (having[word] + 0.5))
                share = text[word] * 2.2 / (text[word] + 1.2 * (0.25 + 0.75 * lengths[n] / average))
                scores[n] = scores.get(n, 0) + weight * share
        results.append([chunks[n] for n in sorted(scores, key=lambda n: -scores[n])])
    return results


def words(text):
    """Lower-case words without the endings that change with number and tense, and numbers as they are written."""
    return [stem(word) for word in re.findall(r"[a-z]+|\d[\d,.]*\d|\d", text.lower())]


@functools.cache
def stem(word):
    return re.sub(r"(?<=[a-z]{3})(ing|ed|es|s)$", "", word)


if __name__ == "__main__":
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)  # So that `filings search ... | head` ends without an error.
    main()
