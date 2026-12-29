"""What code decides about a task, and the quotes that a second model has to find for it.

A model that is only asked whether a chunk supports a clue likes to say yes. So, as in Chroma's report, the verifier
copies out the words that prove it, and code looks whether they are there. It also copies out what speaks against it.
"""

import asyncio
import re
import string
import unicodedata
from pathlib import Path

import corpus
import grade
from tool.try_draft import found_at_once

from minicomb import LLM, Workspace, check

HERE = Path(__file__).parent
TRIES = 3
"""How often the verifier may quote wrongly before the chunk counts as failed, as published."""

CHUNK = {
    "type": "object",
    "properties": {"chunk_id": {"type": "string"}, "reasoning": {"type": "string"}},
    "required": ["chunk_id", "reasoning"],
    "additionalProperties": False,
}
BRIDGE = CHUNK | {
    "properties": {"clue": {"type": "string", "minLength": 20}, **CHUNK["properties"]},
    "required": ["clue", *CHUNK["required"]],
}
ALSO = {"type": "array", "items": CHUNK}
QUOTES = {
    "type": "object",
    "properties": {
        "clue_quotes": {"type": "array", "items": {"type": "string"}},
        "chunk_quotes": {"type": "array", "items": {"type": "string"}},
        "truth_quotes": {"type": "array", "items": {"type": "string"}},
        "contradicts": {"type": "array", "items": {"type": "string"}},
        "reasoning": {"type": "string"},
    },
    "required": ["clue_quotes", "chunk_quotes", "truth_quotes", "contradicts", "reasoning"],
    "additionalProperties": False,
}


def clues_schema(chunks: int) -> dict:
    text = {"type": "string", "minLength": 1}
    supporting = {"type": "array", "items": CHUNK, "minItems": chunks, "maxItems": chunks}
    return {
        "type": "object",
        "properties": {"clues": text, "question": text, "truth": text, "supporting_items": supporting},
        "required": ["clues", "question", "truth", "supporting_items"],
        "additionalProperties": False,
    }


def ask(name: str, **values: object) -> str:
    """A prompt from prompts/, with its `$names` filled in."""
    return string.Template((HERE / "prompts" / f"{name}.md").read_text()).substitute(values)


def contains(text: str, quote: str) -> bool:
    """Like Chroma's comparison without its loosest steps. It overlooks case, white space, and most signs."""
    return bool(_plain(quote)) and _plain(quote) in _plain(text)


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub("[\u2018-\u201b\u2032]", "'", text)
    text = re.sub("[\u2010-\u2014]", "-", text)
    return " ".join(re.sub(r"[^\w\s'.%-]", "", text).split())


def states(text: str, truth: str) -> bool:
    """Whether `text` has the truth as words of its own, so that `7` is not found in `2027`."""
    return bool(re.search(rf"(?<![\w.]){re.escape(_plain(truth))}(?!\w|\.\d)", _plain(text)))


def gives_away(text: str, answer: str) -> bool:
    """Whether `text` has the answer: word for word, the place alone, or the same amount or day written otherwise."""
    if states(text, answer if re.search(r"\d", answer) else answer.split(",")[0]):
        return True
    if grade.is_readable(answer, "number"):
        amounts = re.findall(r"[$€£]\s?\d[\d,.]*(?:\s\w+)?|\d[\d,.]*(?:\s\w+illion|\s?%|\spercent)", text)
        return any(grade.same(answer, amount, "number") for amount in amounts)
    months = "|".join(grade.MONTHS)
    days = re.findall(rf"(?:{months}) \d{{1,2}}|\d{{1,2}} (?:{months})", text, re.IGNORECASE)
    return any(grade.same(day, answer, "date") for day in days)


@check
def clues_can_be_used(
    ws: Workspace, file: str, tickers: list[str], kind: str, solved: tuple[str, ...] = (), bridge: str = ""
):
    """`tickers` are the companies of all hops so far, and the clues are about the last. `solved` are earlier truths,
    and `bridge` is the chunk that led to this company."""
    task = ws.json(file)
    ids = [item["chunk_id"] for item in task["supporting_items"]]
    for chunk_id in ids:
        if chunk_id not in corpus.chunks(tickers[-1]):
            yield f"{file}: {chunk_id} is not a chunk of this company; copy the ID as the search command prints it"
    if len(set(ids)) < len(ids):
        yield f"{file}: each clue needs a chunk of its own, but supporting_items names one twice"
    if not grade.is_readable(task["truth"], kind):
        yield f"{file}: the truth has to be one {kind}, but it is {task['truth']!r}"
    elif not any(states(corpus.text_of(i), task["truth"]) for i in ids if i in corpus.chunks(tickers[-1])):
        yield f"{file}: no supporting chunk has the words {task['truth']!r}; write the truth as a chunk states it"
    if bridge and (bridge in ids or states(corpus.text_of(bridge), task["truth"])):
        yield f"{file}: the bridge's chunk, {bridge}, must not be a supporting chunk, nor have the words of the truth"
    answers = (*solved, task["truth"])
    yield from _tells_too_much(f"{file}: clues", task["clues"], tickers, answers, years=False)
    yield from _tells_too_much(f"{file}: question", task["question"], tickers, answers)


@check
def bridge_can_be_used(ws: Workspace, file: str, tickers: list[str], solved: tuple[str, ...]):
    bridge = ws.json(file)
    company = corpus.company_of(bridge["chunk_id"])
    if company is None:
        yield f"{file}: {bridge['chunk_id']} is not a chunk; copy the ID as the search command prints it"
    elif company in tickers:
        yield f"{file}: {bridge['chunk_id']} is a filing of {company}, but the bridge has to lead to another company"
    yield from _tells_too_much(
        f"{file}: clue", bridge["clue"], [*tickers, *([company] if company else [])], solved, years=False
    )


def _tells_too_much(where: str, text: str, tickers: list[str], answers: tuple[str, ...], *, years: bool = True):
    for name in dict.fromkeys(name for ticker in tickers for name in corpus.names(ticker)):
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.IGNORECASE if " " in name else 0):
            yield f"{where} names a company ({name}); say `the company` or `Company B`"
    for answer in answers:
        if gives_away(text, answer):
            yield f"{where} gives an answer away ({answer!r}); it has to be found first"
    if not years and (year := re.search(r"\b(?:19|20)\d\d\b(?!s)", text)):
        yield f"{where} has the exact year {year[0]}; say it more abstractly, such as `in the early 2020s`"


@check
def one_search_is_not_enough(ws: Workspace, file: str):
    """The source asks its author for this in words. `file` holds clues and a question, or a bridge."""
    for found in found_at_once(ws.json(file), corpus.everyone()):
        yield f"{file}: {found}; say it with other words and without figures, or choose another fact"


@check(keeps="*/quotes.json")
async def quotes_are_found(ws: Workspace, file: str, verifier: LLM, before: str = ""):
    """Chroma's verification: each chunk supports a clue, and one states the truth. `before` is the bridge's clue."""
    task = ws.json(file)
    clues = f"{before} {task['clues']}".strip()
    found = await asyncio.gather(*(_verify(verifier, clues, task, item) for item in task["supporting_items"]))
    for item, quotes in zip(task["supporting_items"], found, strict=True):
        if quotes["fault"]:
            yield f"{file}: chunk {item['chunk_id']} {quotes['fault']}. The verifier says: {quotes['reasoning']}"
    if not any(quotes["truth_quotes"] for quotes in found):
        yield f"{file}: the verifier did not find the truth {task['truth']!r} stated in any supporting chunk"
    ws.write_json(f"{Path(file).parent}/quotes.json", found)


async def _verify(verifier: LLM, clues: str, task: dict, item: dict) -> dict:
    chunk = corpus.text_of(item["chunk_id"])
    message = ask("verify", clues=clues, question=task["question"], truth=task["truth"], chunk=chunk, **item)
    return await quoted(verifier, message, clues, chunk)


@check(keeps="*/bridge-quotes.json")
async def bridge_quotes_are_found(ws: Workspace, file: str, verifier: LLM, earlier: str, truth_chunk: str):
    """The same for the bridge. `earlier` shows the clues, question and truth before it, and `truth_chunk` proves it."""
    bridge = ws.json(file)
    chunk = corpus.text_of(bridge["chunk_id"])
    message = ask("verify-bridge", earlier=earlier, truth_chunk=truth_chunk, chunk=chunk, **bridge)
    quotes = await quoted(verifier, message, bridge["clue"], chunk)
    if quotes["fault"]:
        yield f"{file}: chunk {bridge['chunk_id']} {quotes['fault']}. The verifier says: {quotes['reasoning']}"
    ws.write_json(f"{Path(file).parent}/bridge-quotes.json", quotes)


async def quoted(verifier: LLM, message: str, clues: str, chunk: str, needs_truth: bool = False) -> dict:
    """What the verifier copied out, and as `fault` what is wrong with the chunk, or nothing.

    Two thirds of the quotes have to be found in the clues and in the chunk, and all those of the truth. Words that
    speak against the clue have to be in the chunk too, or the verifier is asked again.
    """
    quotes: dict = {}
    for _ in range(TRIES):
        quotes = await verifier.ask(message, schema=QUOTES)
        if quotes["contradicts"]:
            if all(contains(chunk, quote) for quote in quotes["contradicts"]):
                return quotes | {"fault": f"contradicts the clue with the words {quotes['contradicts']}"}
            continue
        if not quotes["chunk_quotes"] or not quotes["clue_quotes"]:
            return quotes | {"fault": "does not support any clue"}
        if needs_truth and not quotes["truth_quotes"]:
            return quotes | {"fault": "does not state the truth"}
        if (
            _two_thirds(quotes["clue_quotes"], clues)
            and _two_thirds(quotes["chunk_quotes"], chunk)
            and all(contains(chunk, quote) for quote in quotes["truth_quotes"])
        ):
            return quotes | {"fault": ""}
    wrong = f"has no words that prove a clue: {TRIES} times, the quotes were not in the text"
    return quotes | {"contradicts": [], "fault": wrong}


def _two_thirds(quotes: list[str], text: str) -> bool:
    return 3 * sum(contains(text, quote) for quote in quotes) >= 2 * len(quotes)
