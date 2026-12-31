"""Write the finished Harbor task. All of it is ours or copied: the agents only wrote the question and its evidence."""

from pathlib import Path

import corpus

from minicomb import step
from minicomb.components import pack

HERE = Path(__file__).parent

ANSWER_FORMAT = {
    "location": "the place as the filings write it and not as an abbreviation, such as `Lyon` or `Lyon, France`",
    "number": "the number as exactly as the filings give it, with its unit and scale, such as `$1.25 billion` or `47%`",
    "date": "the date as exactly as the filings give it, such as `2024-05-31`, `2024-05` or `2024`",
}


@step
async def package(ws, found: dict) -> None:
    """Build the task and a wrong solution that cites the right chunks but stops at the first answer."""
    last = found["hops"][-1]
    await pack(
        ws,
        HERE / "task",
        "task",
        fill={
            "clues": found["clues"],
            "question": found["question"],
            "answer_format": ANSWER_FORMAT[last["kind"]],
            "companies": len(corpus.COMPANIES),
        },
        files={
            "environment/filings/all/chunks.jsonl": corpus.EVERYONE / "all.jsonl",
            "environment/filings/tool/filings.py": corpus.TOOL / "filings.py",
            "tests/grade.py": HERE / "grade.py",
        },
    )

    facts = [fact["chunks"] for hop in found["hops"] for fact in hop["facts"]]
    stating = {chunk_id for fact in last["facts"] if fact["states_truth"] for chunk_id in fact["chunks"]}
    await ws.write_json(
        "task/tests/expected.json",
        {"truth": last["truth"], "kind": last["kind"], "facts": facts, "answer_chunks": sorted(stating)},
    )
    right = [fact[0] for fact in facts]
    await ws.write_json("task/solution/answer.json", {"answer": last["truth"], "chunks": right})
    await ws.copy("task/solution/solve.sh", "wrong/first-answer/solve.sh")
    await ws.write_json("wrong/first-answer/answer.json", {"answer": found["hops"][0]["truth"], "chunks": right})
