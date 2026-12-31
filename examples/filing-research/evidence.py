"""Find the chunks that prove or contradict each clue and check the verifier's quotes against the filings.

A model that is only asked whether a chunk supports a clue likes to say yes. So, as in Chroma's report, the verifier
copies out the words that prove it, and code looks whether they are there. It also copies out what speaks against it.
"""

from asyncio import gather
from pathlib import Path

import corpus
from tool.filings import ranked
from tool.try_draft import plain, states

from minicomb import LLM, Agent, json_matches, step
from minicomb.components import prompts

prompt = prompts(Path(__file__).parent / "prompts")

MOST = 40
"""How many of the chunks that merely have the words of the truth the verifier looks at."""

TRIES = 3
"""How often the verifier may quote wrongly before the chunk counts as failed, as published."""

CHUNK = {
    "type": "object",
    "properties": {"chunk_id": {"type": "string"}, "reasoning": {"type": "string"}},
    "required": ["chunk_id", "reasoning"],
    "additionalProperties": False,
}
ALSO = {"type": "array", "items": CHUNK}
QUOTE_LISTS = ["clue_quotes", "chunk_quotes", "truth_quotes", "contradicts"]
QUOTES = {
    "type": "object",
    "properties": {key: {"type": "array", "items": {"type": "string"}} for key in QUOTE_LISTS}
    | {"reasoning": {"type": "string"}},
    "required": [*QUOTE_LISTS, "reasoning"],
    "additionalProperties": False,
}


class HopFiles:
    """One hop gives clues and asks a question about one company. Each hop after the first also has a bridge
    from the previous answer to this company.
    """

    def __init__(self, folder: str | Path):
        self.clues = f"{folder}/clues.json"  # The explorer writes the clues, question, answer and supporting chunk IDs.
        self.bridge = f"{folder}/bridge.json"  # The bridger writes the connecting clue and its chunk ID.
        self.quotes = f"{folder}/quotes.json"  # `quotes_are_found` saves the verifier's quotes for each chunk.
        self.bridge_quotes = f"{folder}/bridge-quotes.json"  # `bridge_quotes_are_found` saves the bridge's quotes.
        self.also = f"{folder}/also.json"  # `collect` saves the verifier's findings for other chunks, by fact.


def hop_files(hop: int) -> HopFiles:
    return HopFiles(f"hop-{hop}")


@step
async def collect(ws, hop: int, ticker: str, *, collector: Agent, verifier: LLM) -> tuple[list[str], list[str]]:
    """For each chunk of this hop, find the others that state the same facts. Those count as evidence too.

    Return what in these others contradicts the bridge, and what contradicts the clues.
    """
    file = hop_files(hop).also
    await ws.remove(file)  # What the verifier said in the round before, about the old clues.
    facts = await facts_for(ws, hop)
    also = await gather(*(collect_one(ws, hop, ticker, fact, collector=collector, verifier=verifier) for fact in facts))
    await ws.write_json(file, also)
    about_bridge, about_clues = [], []
    for n, (fact, others) in enumerate(zip(facts, also, strict=True)):
        problems = about_bridge if hop > 1 and n == 0 else about_clues
        problems.extend(
            f"the clue {' '.join(fact['clue_quotes'])!r}: chunk {other['chunk_id']} says {other['contradicts']}. "
            f"The verifier says: {other['reasoning']}"
            for other in others
            if other["contradicts"]
        )
    return about_bridge, about_clues


async def facts_for(ws, hop: int) -> list[dict]:
    """The bridge if there is one, and the supporting chunks, each with the verifier's quotes."""
    files = hop_files(hop)
    draft, quotes = await ws.json(files.clues), await ws.json(files.quotes)
    items = draft["supporting_items"]
    if hop > 1:
        items.insert(0, await ws.json(files.bridge))
        quotes.insert(0, await ws.json(files.bridge_quotes))
    return [item | found for item, found in zip(items, quotes, strict=True)]


@step(writes=())
async def collect_one(ws, hop: int, ticker: str, fact: dict, *, collector: Agent, verifier: LLM) -> list[dict]:
    """Return the other chunks that may state the same fact, with the verifier's quotes.

    With `writes=()`, `collect` gets the result and keeps none of the files written here.
    """
    draft = await ws.json(hop_files(hop).clues)
    about = draft | {
        "clues": await clues_so_far(ws, hop),
        "clue_quotes": listed(fact["clue_quotes"]),
        "chunk_quotes": listed([*fact["chunk_quotes"], *fact["truth_quotes"]]),
    }
    suggested = await ask_collector(ws, collector, ticker, fact, about)
    candidates = other_chunks(ticker, fact, draft, suggested)
    return await gather(*(verify_collected(verifier, chunk_id, fact, about) for chunk_id in candidates))


async def ask_collector(ws, collector: Agent, ticker: str, fact: dict, about: dict) -> set[str]:
    """Return the IDs of chunks the collector thinks support or contradict this clue."""
    # The collector lists its suggestions here. The hop's also.json holds the verifier's findings.
    file, text = "also.json", corpus.shown([fact["chunk_id"]])
    rule = "The original also states the truth, so a chunk is relevant only if it states the truth too."
    await collector.work(
        ws,
        prompt("collect", about, chunk=text, ticker=ticker, file=file, truth_rule=rule if fact["truth_quotes"] else ""),
        writes=file,
        reading=corpus.folders(ticker),
        until=[json_matches(file, ALSO)],
    )
    return {item["chunk_id"] for item in await ws.json(file)}


def other_chunks(ticker: str, fact: dict, draft: dict, suggested: set[str]) -> list[str]:
    """Return the sorted IDs of other chunks to check, including hits for the truth if the original states it."""
    chunks = corpus.chunks(ticker)
    candidates = suggested & chunks.keys()
    if fact["truth_quotes"]:  # The agent may have missed one, and a solver who cites it is right.
        having = [{"id": i, "text": text} for i, text in chunks.items() if states(text, draft["truth"])]
        [best] = ranked(having, [f"{draft['question']} {draft['truth']}"])
        candidates.update(chunk["id"] for chunk in best[:MOST])
    return sorted(candidates - {fact["chunk_id"]})


async def verify_collected(verifier: LLM, chunk_id: str, fact: dict, about: dict) -> dict:
    """Return the chunk ID, the verifier's quotes and any reason the chunk fails to support the clue."""
    chunk, needs_truth = corpus.text_of(chunk_id), bool(fact["truth_quotes"])
    rule = "the words that state the truth itself." if needs_truth else "leave this list empty."
    message = prompt("verify-collected", about, chunk_id=chunk_id, chunk=chunk, truth_rule=rule)
    quotes = await quoted(verifier, message, " ".join(fact["clue_quotes"]), chunk, needs_truth=needs_truth)
    return {"chunk_id": chunk_id} | quotes


def listed(quotes: list[str]) -> str:
    return "\n".join(f"- {quote}" for quote in quotes)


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


def contains(text: str, quote: str) -> bool:
    """Like Chroma's comparison without its loosest steps. It overlooks case, white space, and most signs."""
    return bool(plain(quote)) and plain(quote) in plain(text)


async def clues_so_far(ws, hops: int) -> str:
    """What the solver reads before the question: a paragraph for each hop, which begins with the bridge to it."""
    paragraphs = [(await ws.json(hop_files(1).clues))["clues"]]
    for hop in range(2, hops + 1):
        files = hop_files(hop)
        bridge, draft = await ws.json(files.bridge), await ws.json(files.clues)
        paragraphs.append(f"{bridge['clue']} {draft['clues']}")
    return "\n\n".join(paragraphs)


async def summary(ws, tickers: list[str], kinds: list[str]) -> dict:
    """The whole question, and for each hop what proves it."""
    hops = []
    for hop, (ticker, kind) in enumerate(zip(tickers, kinds, strict=True), 1):
        files = hop_files(hop)
        draft, also = await ws.json(files.clues), await ws.json(files.also)
        # Leave out chunks that do not support the clue. A contradiction never gets here because
        # `add_hop` asks for another draft or rejects the item after the last round.
        facts = [
            {
                "clue": fact["clue_quotes"],
                "proof": fact["chunk_quotes"],
                "states_truth": bool(fact["truth_quotes"]),
                "chunks": [fact["chunk_id"], *(other["chunk_id"] for other in others if not other["fault"])],
            }
            for fact, others in zip(await facts_for(ws, hop), also, strict=True)
        ]
        hops.append(dict(company=ticker, question=draft["question"], truth=draft["truth"], kind=kind, facts=facts))
    return {"clues": await clues_so_far(ws, len(tickers)), "question": hops[-1]["question"], "hops": hops}
