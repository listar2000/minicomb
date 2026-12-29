"""Turn a company's SEC filings into a research task that leads from this company to a second one.

The stages, prompts and numbers are those of the data generator behind Chroma's search model Context-1. README.md says
what is the same and what is not.
"""

import json
import random
from asyncio import gather
from pathlib import Path

import corpus
from checks import (
    ALSO,
    BRIDGE,
    ask,
    bridge_can_be_used,
    bridge_quotes_are_found,
    clues_can_be_used,
    clues_schema,
    one_search_is_not_enough,
    quoted,
    quotes_are_found,
)
from harbor_task import task_files
from tool.filings import ranked
from tool.try_draft import states

from minicomb import LLM, Agent, Reject, json_matches, step, unchanged, verify
from minicomb.harbor import noop_fails, oracle_passes, solution_fails, solve, valid

KINDS = ("location", "number", "date")
ROUNDS = 3
"""How often a hop may be written, if the filings turn out to contradict it."""
MOST = 40
"""How many of the chunks that merely have the words of the truth the verifier looks at."""

explorer, bridger, collector = Agent("explorer"), Agent("bridger"), Agent("collector")
verifier, solver = LLM("verifier"), Agent("solver")


@step(needs="company.json", makes=["task/", "research.json"])
async def research(ws, extensions: int = 1, trials: int = 4) -> dict:
    """One item is one company. Each extension leads on to another company, as one more hop."""
    if extensions < 1:
        raise ValueError(
            f"extensions is {extensions}, but a task needs at least 1: its question is about another company"
        )
    start = ws.json("company.json")
    draw = random.Random(f"{start['ticker']} {start['seed']}")
    kinds = [draw.choice(KINDS) for _ in range(extensions + 1)]
    chunks = starting_chunks(start["ticker"], draw)

    tickers, attempts = [], {}
    for hop, kind in enumerate(kinds, 1):
        ticker, attempts[f"hop {hop}"] = await add_hop(ws, hop, tickers or [start["ticker"]], kind, chunks)
        tickers.append(ticker)

    found = summary(ws, tickers, kinds)
    await package(ws, found)
    stops_halfway = solution_fails("wrong/first-answer", task="task")
    report = await verify(ws, [valid.at("task"), (oracle_passes.at("task"), noop_fails.at("task"), stops_halfway)])
    report.require()
    tried = await solve(ws.at("task"), solver, times=trials, replacements=2)
    rewards = [tried.logs.json(name) for name in tried.logs.files("*/verifier/reward.json")]
    measured = {name: round(sum(each[name] for each in rewards) / len(rewards), 2) for name in rewards[0]}
    ws.write_json("research.json", found | {"attempts": attempts, "solver": measured})
    return {
        "companies": tickers,
        "answer": found["hops"][-1]["truth"],
        "evidence": [len(fact["chunks"]) for hop in found["hops"] for fact in hop["facts"]],
        "attempts": attempts,
        "pass_rate": tried.pass_rate,
    }


@step
async def add_hop(ws, hop: int, tickers: list[str], kind: str, chunks: list[str]) -> tuple[str, list[dict]]:
    """Write one hop. If the filings contradict a clue, write it again. Return its company, and the attempts it took."""
    ticker, about_bridge, about_clues, rounds = tickers[0], [], [], []
    for n in range(ROUNDS):
        attempts = {}
        if hop > 1 and (n == 0 or about_bridge):  # Another bridge may lead to another company, which needs new clues.
            ws.remove(f"hop-{hop}/clues.json")
            ticker, attempts["bridge"] = await bridge(ws, hop, tickers, about_bridge)
            about_clues = []
        if hop == 1:
            attempts["explore"] = await explore(ws, ticker, kind, chunks, about_clues)
        else:
            attempts["extend"] = await extend(ws, hop, [*tickers, ticker], kind, about_clues)
        rounds.append(attempts)
        about_bridge, about_clues = await collect(ws, hop, ticker)
        if not about_bridge and not about_clues:
            return ticker, rounds
    against = [*about_bridge, *about_clues]
    raise Reject(f"after {ROUNDS} rounds, the filings still contradict the clues of hop {hop}: {against}")


def tried(file: str) -> str:
    """The part of a writer's prompt that says what will be tested."""
    return ask("tried", file=file, companies=len(corpus.COMPANIES))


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


@step(makes="hop-1/")
async def explore(ws, ticker: str, kind: str, chunks: list[str], against: list[str]) -> int:
    file, company = "hop-1/clues.json", corpus.COMPANIES[ticker]["name"]
    work = await explorer.work(
        ws,
        ask(
            "explore",
            company=company,
            ticker=ticker,
            kind=kind,
            chunks=corpus.shown(chunks),
            file=file,
            tried=tried(file),
        )
        + again(file, against),
        makes=file,
        reading=corpus.folders(ticker) | {"everyone": corpus.EVERYONE},
        until=[
            json_matches(file, clues_schema(chunks=3)),
            clues_can_be_used.bind(file=file, tickers=[ticker], kind=kind),
            one_search_is_not_enough.bind(file=file),
            quotes_are_found.bind(file=file, verifier=verifier),
        ],
    )
    return work.attempts


@step
async def bridge(ws, hop: int, tickers: list[str], against: list[str]) -> tuple[str, int]:
    """Find a fact about another company that connects to the last answer. Return this company's ticker."""
    file, last = f"hop-{hop}/bridge.json", ws.json(f"hop-{hop - 1}/clues.json")
    quotes = ws.json(f"hop-{hop - 1}/quotes.json")
    stating = next(item for item, quote in zip(last["supporting_items"], quotes, strict=True) if quote["truth_quotes"])
    earlier, truth_chunk = so_far(ws, hop), corpus.text_of(stating["chunk_id"])
    others = corpus.folders(*(ticker for ticker in corpus.COMPANIES if ticker not in tickers))
    work = await bridger.work(
        ws,
        ask("bridge", letter=letter(hop), earlier=earlier, truth_chunk=truth_chunk, file=file, tried=tried(file))
        + again(file, against),
        makes=file,
        reading=others | {"everyone": corpus.EVERYONE},
        until=[
            unchanged(ws, "company.json", *(f"hop-{n}/" for n in range(1, hop))),
            json_matches(file, BRIDGE),
            bridge_can_be_used.bind(file=file, tickers=tickers, solved=solved(ws, hop)),
            one_search_is_not_enough.bind(file=file),
            bridge_quotes_are_found.bind(file=file, verifier=verifier, earlier=earlier, truth_chunk=truth_chunk),
        ],
    )
    return corpus.company_of(ws.json(file)["chunk_id"]), work.attempts


@step
async def extend(ws, hop: int, tickers: list[str], kind: str, against: list[str]) -> int:
    """Add two clues and a new question about the company that the bridge leads to."""
    file, found, ticker = f"hop-{hop}/clues.json", ws.json(f"hop-{hop}/bridge.json"), tickers[-1]
    prompt = ask(
        "extend",
        letter=letter(hop),
        company=corpus.COMPANIES[ticker]["name"],
        ticker=ticker,
        kind=kind,
        earlier=so_far(ws, hop),
        bridge_clue=found["clue"],
        bridge_chunk=corpus.shown([found["chunk_id"]]),
        file=file,
        tried=tried(file),
    )
    work = await explorer.work(
        ws,
        prompt + again(file, against),
        makes=file,
        reading=corpus.folders(ticker) | {"everyone": corpus.EVERYONE},
        until=[
            unchanged(ws, "company.json", f"hop-{hop}/bridge*", *(f"hop-{n}/" for n in range(1, hop))),
            json_matches(file, clues_schema(chunks=2)),
            clues_can_be_used.bind(
                file=file, tickers=tickers, kind=kind, solved=solved(ws, hop), bridge=found["chunk_id"]
            ),
            one_search_is_not_enough.bind(file=file),
            quotes_are_found.bind(file=file, verifier=verifier, before=found["clue"]),
        ],
    )
    return work.attempts


def so_far(ws, hop: int) -> str:
    """The clues of all hops before this one, with the last question and its answer."""
    last = ws.json(f"hop-{hop - 1}/clues.json")
    return f"Clues: {clues(ws, hop - 1)}\n\nQuestion: {last['question']}\n\nAnswer: {last['truth']}"


def clues(ws, hops: int) -> str:
    """What the solver reads before the question: a paragraph for each hop, which begins with the bridge to it."""
    paragraphs = [ws.json("hop-1/clues.json")["clues"]]
    for hop in range(2, hops + 1):
        paragraphs.append(f"{ws.json(f'hop-{hop}/bridge.json')['clue']} {ws.json(f'hop-{hop}/clues.json')['clues']}")
    return "\n\n".join(paragraphs)


def solved(ws, hop: int) -> tuple[str, ...]:
    return tuple(ws.json(f"hop-{n}/clues.json")["truth"] for n in range(1, hop))


def letter(hop: int) -> str:
    return chr(ord("A") + hop - 1)


@step
async def collect(ws, hop: int, ticker: str) -> tuple[list[str], list[str]]:
    """For each chunk of this hop, find the others that state the same facts. Those count as evidence too.

    Return what in these others contradicts the bridge, and what contradicts the clues.
    """
    ws.remove(f"hop-{hop}/also-*.json")
    facts = evidence(ws, hop)
    copies = [ws.fork() for _ in facts]
    await gather(
        *(collect_one(copy, hop, ticker, n, fact) for n, (copy, fact) in enumerate(zip(copies, facts, strict=True), 1))
    )
    for n, copy in enumerate(copies, 1):
        ws.adopt(copy, f"hop-{hop}/also-{n}.json")
    against = [
        [
            f"the clue {' '.join(fact['clue_quotes'])!r}: chunk {other['chunk_id']} says {other['contradicts']}. "
            f"The verifier says: {other['reasoning']}"
            for other in ws.json(f"hop-{hop}/also-{n}.json")
            if other["contradicts"]
        ]
        for n, fact in enumerate(facts, 1)
    ]
    about_bridge = against.pop(0) if hop > 1 else []
    return about_bridge, [problem for problems in against for problem in problems]


def evidence(ws, hop: int) -> list[dict]:
    """The bridge if there is one, and the supporting chunks, each with the verifier's quotes."""
    items = list(
        zip(ws.json(f"hop-{hop}/clues.json")["supporting_items"], ws.json(f"hop-{hop}/quotes.json"), strict=True)
    )
    if hop > 1:
        items.insert(0, (ws.json(f"hop-{hop}/bridge.json"), ws.json(f"hop-{hop}/bridge-quotes.json")))
    return [item | quotes for item, quotes in items]


@step
async def collect_one(ws, hop: int, ticker: str, n: int, fact: dict) -> None:
    file, task = f"hop-{hop}/also-{n}.json", ws.json(f"hop-{hop}/clues.json")
    states_truth = bool(fact["truth_quotes"])
    about = {
        "clues": clues(ws, hop),
        "question": task["question"],
        "truth": task["truth"],
        "clue_quotes": listed(fact["clue_quotes"]),
        "chunk_quotes": listed([*fact["chunk_quotes"], *fact["truth_quotes"]]),
    }
    rule = "The original also states the truth, so a chunk is relevant only if it states the truth too."
    await collector.work(
        ws,
        ask(
            "collect",
            **about,
            chunk=corpus.shown([fact["chunk_id"]]),
            ticker=ticker,
            file=file,
            truth_rule=rule if states_truth else "",
        ),
        makes=file,
        reading=corpus.folders(ticker),
        until=[json_matches(file, ALSO)],
    )
    rule = "the words that state the truth itself." if states_truth else "leave this list empty."
    candidates = {item["chunk_id"] for item in ws.json(file)} & corpus.chunks(ticker).keys()
    if states_truth:  # The agent may have missed one, and a solver who cites it is right.
        having = [{"id": i, "text": text} for i, text in corpus.chunks(ticker).items() if states(text, task["truth"])]
        [best] = ranked(having, [f"{task['question']} {task['truth']}"])
        candidates |= {chunk["id"] for chunk in best[:MOST]}
    candidates = sorted(candidates - {fact["chunk_id"]})
    found = await gather(
        *(
            quoted(
                verifier,
                ask("verify-collected", **about, chunk_id=i, chunk=corpus.text_of(i), truth_rule=rule),
                " ".join(fact["clue_quotes"]),
                corpus.text_of(i),
                needs_truth=states_truth,
            )
            for i in candidates
        )
    )
    # A chunk that fails is left out, and the task goes on without it, unless it contradicts the clue.
    ws.write_json(file, [{"chunk_id": i} | quotes for i, quotes in zip(candidates, found, strict=True)])


def listed(quotes: list[str]) -> str:
    return "\n".join(f"- {quote}" for quote in quotes)


def summary(ws, tickers: list[str], kinds: list[str]) -> dict:
    """The whole question, and for each hop what proves it."""
    hops = []
    for hop, (ticker, kind) in enumerate(zip(tickers, kinds, strict=True), 1):
        task, facts = ws.json(f"hop-{hop}/clues.json"), []
        for n, fact in enumerate(evidence(ws, hop), 1):
            also = [item["chunk_id"] for item in ws.json(f"hop-{hop}/also-{n}.json") if not item["fault"]]
            facts.append(
                {
                    "clue": fact["clue_quotes"],
                    "proof": fact["chunk_quotes"],
                    "states_truth": bool(fact["truth_quotes"]),
                    "chunks": [fact["chunk_id"], *also],
                }
            )
        hops.append(
            {"company": ticker, "question": task["question"], "truth": task["truth"], "kind": kind, "facts": facts}
        )
    return {"clues": clues(ws, len(tickers)), "question": hops[-1]["question"], "hops": hops}


@step(makes=["task/", "wrong/"])
async def package(ws, found: dict) -> None:
    for name, content in task_files(found).items():
        if isinstance(content, Path):
            ws.copy(content, name)
        else:
            ws.write(name, content if isinstance(content, str) else json.dumps(content, indent=2, ensure_ascii=False))
