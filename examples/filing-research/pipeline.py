"""Turn a company's SEC filings into a research task that leads from this company to a second one.

The stages, prompts and numbers follow the data generator behind Chroma's search model Context-1. NOTES.md says
where we differ.
"""

import random

import checks
import corpus
from evidence import clues_so_far, collect, facts_for, hop_files, prompt, summary
from harbor_task import package

from minicomb import LLM, Agent, Reject, SettingsError, json_matches, step, verify
from minicomb.components import name_task
from minicomb.components.harbor import proven
from minicomb.harbor import solve

KINDS = ("location", "number", "date")
ROUNDS = 3
"""How often a hop may be written, if the filings turn out to contradict it."""

explorer = Agent("explorer")
verifier = LLM("verifier")
collector = Agent("collector")
bridger = Agent("bridger")
solver = Agent("solver")


@step(input="company.json", writes=["task-*/", "research.json"])
async def research(ws, extensions: int = 1, tries: int = 4) -> dict:
    """One item is one company. Each extension leads on to another company, as one more hop."""
    if extensions < 1:
        raise SettingsError(
            f"extensions is {extensions}, but a task needs at least 1: its question is about another company"
        )
    start = await ws.json("company.json")
    draw = random.Random(f"{start['ticker']} {start['seed']}")
    kinds = [draw.choice(KINDS) for _ in range(extensions + 1)]
    chunks = starting_chunks(start["ticker"], draw)

    tickers, attempts = [], {}
    for hop, kind in enumerate(kinds, 1):
        ticker, attempts[f"hop {hop}"] = await add_hop(ws, hop, tickers or [start["ticker"]], kind, chunks)
        tickers.append(ticker)

    found = await summary(ws, tickers, kinds)
    await package(ws, found)
    (await verify(ws, proven("task", wrong="wrong/first-answer"))).require()
    trials = await solve(ws.at("task"), solver, times=tries, replacements=2)
    rewards = [await trials.logs.json(name) for name in await trials.logs.files("*/verifier/reward.json")]
    # grade.py also measures how much of the evidence the solver found.
    measured = {name: round(sum(each[name] for each in rewards) / len(rewards), 2) for name in rewards[0]}
    # A solver may see the name of its task, so this one says nothing about the companies.
    await ws.copy("task", await name_task(ws, "filings"))
    await ws.write_json("research.json", found | {"attempts": attempts, "solver": measured})
    return {
        "companies": tickers,
        "answer": found["hops"][-1]["truth"],
        "evidence": [len(fact["chunks"]) for hop in found["hops"] for fact in hop["facts"]],
        "attempts": attempts,
        "pass_rate": trials.pass_rate,
    }


@step
async def add_hop(ws, hop: int, tickers: list[str], kind: str, chunks: list[str]) -> tuple[str, list[dict]]:
    """Write one hop and return its company and the attempts it took.

    `tickers` holds the starting company for the first hop and the companies so far for each later hop.
    If the filings contradict only the clues, keep the bridge and rewrite the clues.
    """
    ticker, about_bridge, about_clues, rounds = tickers[0], [], [], []
    for n in range(ROUNDS):
        attempts = {}
        if hop == 1:
            attempts["explore"] = await explore(ws, ticker, kind, chunks, about_clues)
        else:
            if n == 0 or about_bridge:  # Another bridge may lead to another company, which needs new clues.
                await ws.remove(hop_files(hop).clues)
                ticker, attempts["bridge"] = await bridge(ws, hop, tickers, about_bridge)
                about_clues = []
            attempts["extend"] = await extend(ws, hop, [*tickers, ticker], kind, about_clues)
        rounds.append(attempts)
        about_bridge, about_clues = await collect(ws, hop, ticker, collector=collector, verifier=verifier)
        if not about_bridge and not about_clues:
            return ticker, rounds
    against = [*about_bridge, *about_clues]
    raise Reject(f"after {ROUNDS} rounds, the filings still contradict the clues of hop {hop}: {against}")


@step
async def explore(ws, ticker: str, kind: str, chunks: list[str], against: list[str]) -> int:
    file, company = hop_files(1).clues, corpus.COMPANIES[ticker]["name"]
    message = prompt(
        "explore", company=company, ticker=ticker, kind=kind, chunks=corpus.shown(chunks), file=file, tried=tried(file)
    )
    work = await explorer.work(
        ws,
        message + again(file, against),
        writes=file,
        # With `everyone` the explorer can test whether one search gives the answer away.
        reading=corpus.folders(ticker) | {"everyone": corpus.EVERYONE},
        until=[
            json_matches(file, checks.clues_schema(chunks=3)),
            checks.clues_can_be_used.bind(file=file, tickers=[ticker], kind=kind),
            checks.one_search_is_not_enough.bind(file=file),
            # This check saves the verifier's quotes, including `truth_quotes`, in quotes.json for `facts_for`.
            checks.quotes_are_found.bind(file=file, verifier=verifier),
        ],
    )
    return work.attempts


@step
async def bridge(ws, hop: int, tickers: list[str], against: list[str]) -> tuple[str, int]:
    """Find a fact about another company that connects to the last answer. Return this company's ticker."""
    file, earlier = hop_files(hop).bridge, await so_far(ws, hop)
    facts = await facts_for(ws, hop - 1)
    truth_chunk = next(corpus.text_of(fact["chunk_id"]) for fact in facts if fact["truth_quotes"])
    others = corpus.folders(*(ticker for ticker in corpus.COMPANIES if ticker not in tickers))
    work = await bridger.work(
        ws,
        prompt("bridge", letter=letter(hop), earlier=earlier, truth_chunk=truth_chunk, file=file, tried=tried(file))
        + again(file, against),
        writes=file,
        reading=others | {"everyone": corpus.EVERYONE},
        until=[
            json_matches(file, checks.BRIDGE),
            checks.bridge_can_be_used.bind(file=file, tickers=tickers, solved=await solved(ws, hop)),
            checks.one_search_is_not_enough.bind(file=file),
            checks.bridge_quotes_are_found.bind(file=file, verifier=verifier, earlier=earlier, truth_chunk=truth_chunk),
        ],
    )
    return corpus.company_of((await ws.json(file))["chunk_id"]), work.attempts


@step
async def extend(ws, hop: int, tickers: list[str], kind: str, against: list[str]) -> int:
    """Add two clues and a new question about the company that the bridge leads to."""
    files, ticker = hop_files(hop), tickers[-1]
    file, link = files.clues, await ws.json(files.bridge)
    message = prompt(
        "extend",
        letter=letter(hop),
        company=corpus.COMPANIES[ticker]["name"],
        ticker=ticker,
        kind=kind,
        earlier=await so_far(ws, hop),
        bridge_clue=link["clue"],
        bridge_chunk=corpus.shown([link["chunk_id"]]),
        file=file,
        tried=tried(file),
    )
    work = await explorer.work(
        ws,
        message + again(file, against),
        writes=file,
        reading=corpus.folders(ticker) | {"everyone": corpus.EVERYONE},
        until=[
            json_matches(file, checks.clues_schema(chunks=2)),
            checks.clues_can_be_used.bind(
                file=file, tickers=tickers, kind=kind, solved=await solved(ws, hop), bridge=link["chunk_id"]
            ),
            checks.one_search_is_not_enough.bind(file=file),
            checks.quotes_are_found.bind(file=file, verifier=verifier, before=link["clue"]),
        ],
    )
    return work.attempts


async def so_far(ws, hop: int) -> str:
    """The clues of all hops before this one, with the last question and its answer."""
    last = await ws.json(hop_files(hop - 1).clues)
    return f"Clues: {await clues_so_far(ws, hop - 1)}\n\nQuestion: {last['question']}\n\nAnswer: {last['truth']}"


async def solved(ws, hop: int) -> tuple[str, ...]:
    return tuple([(await ws.json(hop_files(n).clues))["truth"] for n in range(1, hop)])


def letter(hop: int) -> str:
    return chr(ord("A") + hop - 1)


def tried(file: str) -> str:
    """The part of a writer's prompt that says what will be tested."""
    return prompt("tried", file=file, companies=len(corpus.COMPANIES))


def again(file: str, against: list[str]) -> str:
    """What the agent hears in a second round, below its task."""
    if not against:
        return ""
    found = "\n".join(f"- {problem}" for problem in against)
    return f"\n## Your last draft\n\nIt is still in `{file}`. Other chunks of the filings contradict it:\n\n{found}\n"


def starting_chunks(ticker: str, draw: random.Random) -> list[str]:
    """Five random chunks of the annual report, and three from a filing on each of up to three other forms."""
    forms = corpus.by_form(ticker)
    annual = next((form for form in ("10-K", "20-F") if form in forms), None)
    if annual is None:
        raise Reject(f"{ticker} has no annual report among its filings")
    chosen = draw.sample(forms.pop(annual), 5)
    for form in draw.sample(sorted(forms), min(3, len(forms))):
        filing = draw.choice(forms[form]).split("_")[0]
        chunks = [chunk_id for chunk_id in forms[form] if chunk_id.startswith(f"{filing}_")]
        chosen += draw.sample(chunks, min(3, len(chunks)))
    return chosen
