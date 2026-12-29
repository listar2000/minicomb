"""Write the finished Harbor task. All of it is ours or copied: the agents only wrote the question and its evidence."""

import string
from pathlib import Path

import corpus

HERE = Path(__file__).parent

ANSWER_FORMAT = {
    "location": "the place as the filings write it and not as an abbreviation, such as `Lyon` or `Lyon, France`",
    "number": "the number as exactly as the filings give it, with its unit and scale, such as `$1.25 billion` or `47%`",
    "date": "the date as exactly as the filings give it, such as `2024-05-31`, `2024-05` or `2024`",
}


def task_files(found: dict) -> dict:
    """What goes into the workspace, by name: text, a value for a JSON file, or the path of a file or folder."""
    last = found["hops"][-1]
    facts = [fact["chunks"] for hop in found["hops"] for fact in hop["facts"]]
    stating = {chunk_id for fact in last["facts"] if fact["states_truth"] for chunk_id in fact["chunks"]}
    instruction = string.Template((HERE / "task/instruction.md").read_text()).substitute(
        clues=found["clues"],
        question=found["question"],
        answer_format=ANSWER_FORMAT[last["kind"]],
        companies=len(corpus.COMPANIES),
    )
    right = [fact[0] for fact in facts]
    return {
        "task": HERE / "task",
        "task/instruction.md": instruction,
        "task/environment/filings/all/chunks.jsonl": corpus.EVERYONE / "all.jsonl",
        "task/environment/filings/tool/filings.py": corpus.TOOL / "filings.py",
        "task/solution/answer.json": {"answer": last["truth"], "chunks": right},
        "task/tests/grade.py": HERE / "grade.py",
        "task/tests/expected.json": {
            "truth": last["truth"],
            "kind": last["kind"],
            "facts": facts,
            "answer_chunks": sorted(stating),
        },
        "wrong/first-answer/solve.sh": HERE / "task/solution/solve.sh",
        "wrong/first-answer/answer.json": {"answer": found["hops"][0]["truth"], "chunks": right},
    }
