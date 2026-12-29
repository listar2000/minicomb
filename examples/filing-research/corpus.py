"""The filings that `index.py` cut into chunks."""

import functools
import json
import re
from pathlib import Path

HERE = Path(__file__).parent
CORPUS = HERE / "corpus"
TOOL = HERE / "tool"
EVERYONE = CORPUS / "everyone"
"""All filings in one file, `all.jsonl`, sorted by their numbers."""
COMPANIES = json.loads((HERE / "companies.json").read_text())


@functools.cache
def chunks(ticker: str) -> dict[str, str]:
    """The text of each of a company's chunks, by its ID."""
    path = CORPUS / ticker / "chunks.jsonl"
    if not path.exists():
        raise FileNotFoundError(f"{path} is missing; run `uv run index.py` first")
    return {chunk["id"]: chunk["text"] for chunk in map(json.loads, path.read_text().splitlines())}


def everyone() -> list[dict[str, str]]:
    """The chunks of all companies."""
    return [{"id": chunk_id, "text": text} for ticker in COMPANIES for chunk_id, text in chunks(ticker).items()]


def company_of(chunk_id: str) -> str | None:
    """The ticker of the company that filed it."""
    return next((ticker for ticker in COMPANIES if chunk_id in chunks(ticker)), None)


def text_of(chunk_id: str) -> str:
    return next(chunks(ticker)[chunk_id] for ticker in COMPANIES if chunk_id in chunks(ticker))


def shown(chunk_ids: list[str]) -> str:
    return "\n\n".join(f"---- Chunk ID: {chunk_id} ----\n{text_of(chunk_id)}" for chunk_id in chunk_ids)


def folders(*tickers: str) -> dict[str, Path]:
    """What an agent gets to read: the programs for it, and the filings of these companies only."""
    return {"tool": TOOL} | {ticker: CORPUS / ticker for ticker in tickers}


def by_form(ticker: str) -> dict[str, list[str]]:
    """The IDs of a company's chunks by the form they were filed on, such as `10-K`."""
    forms: dict[str, list[str]] = {}
    for chunk_id, text in chunks(ticker).items():
        form = re.search(r"^Form: ([^,\n]+)", text, re.MULTILINE)
        forms.setdefault(form[1] if form else "", []).append(chunk_id)
    return forms


def names(ticker: str) -> list[str]:
    """What a clue must not say, because it names the company: its ticker, its name, and the name's first word."""
    name = re.split(r",| Inc| Corp| PLC| SA$| Limited", COMPANIES[ticker]["name"])[0]
    first = name.split()[0]
    return [ticker, name, *([first] if len(first) > 3 and "." not in first else [])]
