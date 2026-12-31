"""Checks that send a draft back to its author. The checks for quotes also save them for later steps."""

import asyncio
import re
from pathlib import Path

import corpus
import grade
from evidence import CHUNK, HopFiles, prompt, quoted
from tool.try_draft import found_at_once, states

from minicomb import LLM, Workspace, check

BRIDGE = CHUNK | {
    "properties": {"clue": {"type": "string", "minLength": 20}, **CHUNK["properties"]},
    "required": ["clue", *CHUNK["required"]],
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


def gives_away(text: str, answer: str) -> bool:
    """Whether `text` has the answer: word for word, the place alone, or the same amount or day written otherwise."""
    if states(text, answer if re.search(r"\d", answer) else answer.split(",")[0]):
        return True
    if grade.is_readable(answer, "number"):
        amounts = re.findall(r"[$€£]\s?\.?\d[\d,.]*(?:\s?\w+)?|\d[\d,.]*(?:\s\w+illion|\s?%|\spercent)", text)
        return any(grade.same(answer, amount, "number") for amount in amounts)
    months = "|".join(grade.MONTHS)
    days = re.findall(rf"(?:{months}) \d{{1,2}}|\d{{1,2}} (?:{months})", text, re.IGNORECASE)
    return any(grade.same(day, answer, "date") for day in days)


@check
def clues_can_be_used(ws, file: str, tickers: list[str], kind: str, solved: tuple[str, ...] = (), bridge: str = ""):
    """`tickers` are the companies of all hops so far, and the clues are about the last. `solved` are earlier truths,
    and `bridge` is the chunk that led to this company."""
    draft = ws.json(file)
    ids = [item["chunk_id"] for item in draft["supporting_items"]]
    for chunk_id in ids:
        if chunk_id not in corpus.chunks(tickers[-1]):
            yield f"{file}: {chunk_id} is not a chunk of this company; copy the ID as the search command prints it"
    if len(set(ids)) < len(ids):
        yield f"{file}: each clue needs a chunk of its own, but supporting_items names one twice"
    if not grade.is_readable(draft["truth"], kind):
        needed = f"one {kind}" + (
            ", with at least its month, or a whole year, and nothing else" if kind == "date" else ""
        )
        yield f"{file}: the truth has to be {needed}, but it is {draft['truth']!r}"
    elif not any(states(corpus.text_of(i), draft["truth"]) for i in ids if i in corpus.chunks(tickers[-1])):
        yield f"{file}: no supporting chunk has the words {draft['truth']!r}; write the truth as a chunk states it"
    if bridge and (bridge in ids or states(corpus.text_of(bridge), draft["truth"])):
        yield f"{file}: the bridge's chunk, {bridge}, must not be a supporting chunk, nor have the words of the truth"
    answers = (*solved, draft["truth"])
    yield from _tells_too_much(f"{file}: clues", draft["clues"], tickers, answers, allow_years=False)
    yield from _tells_too_much(f"{file}: question", draft["question"], tickers, answers)


@check
def bridge_can_be_used(ws, file: str, tickers: list[str], solved: tuple[str, ...]):
    bridge = ws.json(file)
    company = corpus.company_of(bridge["chunk_id"])
    if company is None:
        yield f"{file}: {bridge['chunk_id']} is not a chunk; copy the ID as the search command prints it"
    elif company in tickers:
        yield f"{file}: {bridge['chunk_id']} is a filing of {company}, but the bridge has to lead to another company"
    companies = [*tickers, company] if company else tickers
    yield from _tells_too_much(f"{file}: clue", bridge["clue"], companies, solved, allow_years=False)


def _tells_too_much(where: str, text: str, tickers: list[str], answers: tuple[str, ...], *, allow_years: bool = True):
    for name in dict.fromkeys(name for ticker in tickers for name in corpus.names(ticker)):
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.IGNORECASE if " " in name else 0):
            yield f"{where} names a company ({name}); say `the company` or `Company B`"
    for answer in answers:
        if gives_away(text, answer):
            yield f"{where} gives an answer away ({answer!r}); it has to be found first"
    if not allow_years and (year := re.search(r"\b(?:19|20)\d\d\b(?!s)", text)):
        yield f"{where} has the exact year {year[0]}; say it more abstractly, such as `in the early 2020s`"


@check
def one_search_is_not_enough(ws, file: str):
    """In Chroma's code, the prompt asks the author to make the solver search several times.

    `file` holds clues and a question, or a bridge.
    """
    for found in found_at_once(ws.json(file), corpus.everyone()):
        yield f"{file}: {found}; say it with other words and without figures, or choose another fact"


@check(writes=HopFiles("*").quotes)
async def quotes_are_found(ws: Workspace, file: str, verifier: LLM, before: str = ""):
    """Chroma's verification: each chunk supports a clue, and one states the truth. `before` is the bridge's clue."""
    draft = await ws.json(file)
    clues = f"{before} {draft['clues']}".strip()
    found = await asyncio.gather(*(_verify(verifier, clues, draft, item) for item in draft["supporting_items"]))
    for item, quotes in zip(draft["supporting_items"], found, strict=True):
        if quotes["fault"]:
            yield f"{file}: chunk {item['chunk_id']} {quotes['fault']}. The verifier says: {quotes['reasoning']}"
    if not any(quotes["truth_quotes"] for quotes in found):
        yield f"{file}: the verifier did not find the truth {draft['truth']!r} stated in any supporting chunk"
    await ws.write_json(HopFiles(Path(file).parent).quotes, found)


async def _verify(verifier: LLM, clues: str, draft: dict, item: dict) -> dict:
    chunk = corpus.text_of(item["chunk_id"])
    message = prompt("verify", clues=clues, question=draft["question"], truth=draft["truth"], chunk=chunk, **item)
    return await quoted(verifier, message, clues, chunk)


@check(writes=HopFiles("*").bridge_quotes)
async def bridge_quotes_are_found(ws: Workspace, file: str, verifier: LLM, earlier: str, truth_chunk: str):
    """The same for the bridge. `earlier` shows the clues, question and truth before it, and `truth_chunk` proves it."""
    bridge = await ws.json(file)
    chunk = corpus.text_of(bridge["chunk_id"])
    message = prompt("verify-bridge", earlier=earlier, truth_chunk=truth_chunk, chunk=chunk, **bridge)
    quotes = await quoted(verifier, message, bridge["clue"], chunk)
    if quotes["fault"]:
        yield f"{file}: chunk {bridge['chunk_id']} {quotes['fault']}. The verifier says: {quotes['reasoning']}"
    # Nothing in this chunk may count as proof of the answer to come, also if the verifier says so.
    await ws.write_json(HopFiles(Path(file).parent).bridge_quotes, quotes | {"truth_quotes": []})
