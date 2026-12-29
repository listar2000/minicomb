# /// script
# requires-python = ">=3.12"
# dependencies = ["duckdb>=1.1", "tiktoken>=0.8", "tokenizers<1"]
# ///
"""Download the filings of the companies in companies.json and cut them into the chunks that everything here reads.

Run it once, before the pipeline: `uv run index.py`. It takes about six minutes and writes `corpus/`. The text is
SEC filings as the ALEA Institute publishes them (CC BY 4.0), at a fixed revision, so everyone gets the same chunks.
"""

import hashlib
import json
import sys
import tempfile
import urllib.request
from pathlib import Path

import duckdb
import tiktoken
from tokenizers import Tokenizer

HERE = Path(__file__).parent
HUB = "https://huggingface.co"
TOKENIZER = "alea-institute/kl3m-004-128k-cased/resolve/363c3cef8c9f09bceb3d090c96ed1f40bcd78b55/tokenizer.json"
# Annual reports with those of foreign companies, quarterly reports, and current reports: revision and number of files.
SETS = {
    "10-k": ("db0a4540aaf4b7409bb07f704d3e17d55bf4db90", 92),
    "10-q": ("62798a429492eb747fff4d5329d7a8d1f78e0b88", 80),
    "8-k": ("c31d725cb91b3d484b58af84d530fa39a41a4d81", 112),
}
CHUNK_TOKENS = 512
FEWEST_TOKENS = 50


def main() -> None:
    companies = json.loads((HERE / "companies.json").read_text())
    tickers = {company["cik"]: ticker for ticker, company in companies.items()}
    chunks: dict[str, list[dict[str, str]]] = {ticker: [] for ticker in companies}
    numbers: dict[str, int] = {}
    encoding = tiktoken.get_encoding("cl100k_base")
    for cik, accession, form, filed, kind, text in filings(list(tickers)):
        if is_corrupted(text):
            continue
        ticker = tickers[cik]
        name = form if kind == form else f"{form}, {kind}"
        tokens = encoding.encode(text, disallowed_special=())
        for start in range(0, len(tokens) if len(tokens) >= FEWEST_TOKENS else 0, CHUNK_TOKENS):
            piece = encoding.decode(tokens[start : start + CHUNK_TOKENS])
            if is_tabular(piece):
                continue
            number = numbers[accession] = numbers.get(accession, -1) + 1
            head = f"Company: {companies[ticker]['name']}\nFiling Date: {filed}\nForm: {name}\nChunk {number}\n---\n"
            chunks[ticker].append({"id": f"{accession}_{number}", "text": head + piece})
    everyone = sorted((chunk for found in chunks.values() for chunk in found), key=lambda chunk: chunk["id"])
    save("everyone/all.jsonl", everyone)  # As the solver gets them, without a sign of which belong together.
    different = []
    for ticker, found in chunks.items():
        sha256 = save(f"{ticker}/chunks.jsonl", found)
        same = {"": "not known yet", sha256: "as expected"}.get(companies[ticker].get("sha256", ""), "DIFFERENT")
        print(f"{ticker:7} {len(found):5} chunks  sha256 {sha256}  {same}")
        if same == "DIFFERENT":
            different.append(ticker)
    if different:
        sys.exit(f"The chunks of {', '.join(different)} are not those of companies.json, so their IDs may differ too.")


def save(name: str, chunks: list[dict[str, str]]) -> str:
    """Write the chunks into `corpus/`, one to a line, and return the hash of the file."""
    content = "".join(json.dumps(chunk, ensure_ascii=False) + "\n" for chunk in chunks)
    path = HERE / "corpus" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return hashlib.sha256(content.encode()).hexdigest()


def filings(ciks: list[str]):
    """The reports of 2025 and the press releases filed with them, in the order of their dates."""
    wanted = [form for cik in ciks for form in (cik, cik.zfill(10))]
    with tempfile.TemporaryDirectory() as folder:
        path = f"{folder}/tokenizer.json"
        urllib.request.urlretrieve(f"{HUB}/{TOKENIZER}", path)
        tokenizer = Tokenizer.from_file(path)
    db = duckdb.connect()
    db.execute("install httpfs; load httpfs; set threads=4; set memory_limit='3GB'; set preserve_insertion_order=false")
    rows = []
    for name, (revision, files) in SETS.items():
        base = f"{HUB}/datasets/alea-institute/kl3m-data-edgar-{name}/resolve/{revision}/data"
        urls = [f"{base}/train-{n:05d}-of-{files:05d}.parquet" for n in range(files)]
        documents = db.execute(
            """select file, identifier from read_parquet(?, filename='file')
            where filing_date between date '2025-01-01' and date '2025-12-31' and list_has_any(ciks, ?)
            and (document_type = form or document_type like 'EX-99%')""",
            [urls, wanted],
        ).fetchall()
        # The texts file by file, because all at once do not fit into memory.
        for url in sorted({url for url, _ in documents}):
            identifiers = ", ".join(f"'{identifier}'" for file, identifier in documents if file == url)
            rows += db.execute(
                f"""select ciks, accession, form, filing_date, sequence, document_type, tokens
                from read_parquet('{url}') where identifier in ({identifiers})"""
            ).fetchall()
        print(f"{name}: {len(documents)} documents", flush=True)
    for all_ciks, accession, form, filed, _, kind, tokens in sorted(rows, key=lambda row: (row[3], row[1], row[4])):
        [cik] = {cik.lstrip("0") for cik in all_ciks} & set(ciks)
        yield cik, accession, form, filed, kind, tokenizer.decode(tokens, skip_special_tokens=False)


def is_corrupted(text: str) -> bool:
    """Chroma's rule: a binary file, or a start with hardly anything but letters and digits."""
    if any(mark in text[:500] for mark in ("begin 644", "<PDF>", "begin-base64", "%PDF-")):
        return True
    start = "".join(text[:1000].split())
    return len(start) >= 50 and sum(c.isalnum() for c in start) / len(start) > 0.95


def is_tabular(chunk: str) -> bool:
    """At least 70% of the text is in rows of tables. Chroma counts white space instead, but here no row has padding."""
    lines = [line.strip() for line in chunk.splitlines()]
    return sum(len(line) for line in lines if line.startswith("|")) >= 0.7 * sum(map(len, lines))


main()
