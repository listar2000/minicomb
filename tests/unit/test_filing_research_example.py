"""`examples/filing-research` from a company to a graded task, with scripted agents and two small invented companies."""

import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

EXAMPLE = Path(__file__).parents[2] / "examples" / "filing-research"
MODULES = ("pipeline", "checks", "corpus", "grade", "harbor_task")
FILINGS = {
    "AAA": {
        "0001-25-1_0": "Form: 10-K\n---\nMs. Reed joined the board in 1998. She ran a school for nurses.",
        "0001-25-1_1": "Form: 10-K\n---\nWe closed eleven stores in the third quarter.",
        "0001-25-1_2": "Form: 10-K\n---\nOur new warehouse is in Lyon, France, and opened in June.",
        "0001-25-1_3": "Form: 10-K\n---\nWe employ 512 people.",
        "0001-25-1_4": "Form: 10-K\n---\nOur fiscal year ends in December.",
        "0001-25-2_0": "Form: 8-K, EX-99.1\n---\nThe company opened a warehouse in Lyon, France.",
    },
    "BBB": {
        "0002-25-1_0": "Form: 10-K\n---\nOur head office is in Lyon, France.",
        "0002-25-1_1": "Form: 10-K\n---\nWe renewed our loan of $$450 million in March.".replace("$$", "$"),
        "0002-25-1_2": "Form: 10-K\n---\nTwo customers bring in most of our sales.",
    },
}
FIRST = {
    "clues": "A company has a director who once led a school. It gave up several shops, and it opened a depot.",
    "question": "In which city is the depot?",
    "truth": "Lyon, France",
    "supporting_items": [{"chunk_id": f"0001-25-1_{n}", "reasoning": "It says so."} for n in range(3)],
}
BRIDGE = {
    "clue": "The city of the depot is also where Company B has its head office.",
    "chunk_id": "0002-25-1_0",
    "reasoning": "Both are in the same city.",
}
SECOND = {
    "clues": "Company B depends on very few buyers. It extended a loan in spring.",
    "question": "How large is the loan?",
    "truth": "$450 million",
    "supporting_items": [{"chunk_id": f"0002-25-1_{n}", "reasoning": "It says so."} for n in (1, 2)],
}


@pytest.fixture
def example(monkeypatch, tmp_path):
    """The example's modules, reading the invented filings. Other examples have modules of the same names."""
    before = {name: sys.modules.pop(name, None) for name in MODULES}
    monkeypatch.syspath_prepend(EXAMPLE)
    pipeline = importlib.import_module("pipeline")
    companies = {"AAA": {"name": "Alder Stores, Inc."}, "BBB": {"name": "Birch Foods Corp."}}
    monkeypatch.setattr(sys.modules["corpus"], "CORPUS", tmp_path / "corpus")
    monkeypatch.setattr(sys.modules["corpus"], "COMPANIES", companies)
    for ticker, chunks in FILINGS.items():
        (tmp_path / "corpus" / ticker).mkdir(parents=True)
        lines = [json.dumps({"id": i, "text": f"Company: {ticker}\n{text}"}) for i, text in chunks.items()]
        (tmp_path / "corpus" / ticker / "chunks.jsonl").write_text("\n".join(lines))
    yield pipeline
    for name in MODULES:
        sys.modules.pop(name, None)
        if before[name]:
            sys.modules[name] = before[name]


async def test_each_check_sends_back_what_it_is_there_to_refuse_and_the_finished_task_grades(world, example):
    world.limits["attempts"] = 4
    world.arguments["trials"] = 1

    def explorer(turn):
        if turn.chat == 2:
            return turn.write("hop-2/clues.json", json.dumps(SECOND))
        assert not (turn.reading / "BBB").exists(), "the explorer has the filings of one company only"
        wrong = [
            FIRST | {"clues": "Alder Stores opened a depot in 2025.", "truth": "Paris"},
            FIRST | {"question": "Is the depot in Lyon, France?"},
            FIRST | {"clues": FIRST["clues"] + " It has a fleet of ships."},
        ]
        turn.write("hop-1/clues.json", json.dumps([*wrong, FIRST][turn.number - 1]))

    def bridger(turn):
        assert not (turn.reading / "AAA").exists(), "the bridge has to lead to another company"
        clue = "Company B has its head office in Lyon, France, too." if turn.number == 1 else BRIDGE["clue"]
        turn.write("hop-2/bridge.json", json.dumps(BRIDGE | {"clue": clue}))

    def collector(turn):
        found = [{"chunk_id": i, "reasoning": "The same."} for i in ("0001-25-2_0", "0001-25-1_4", "invented")]
        file = turn.message.split("Write `")[1].split("`")[0]
        turn.write(file, json.dumps(found if file == "hop-1/also-3.json" else []))

    def verifier(request):
        """It quotes the chunk's own words, except that it finds no ships and invents quotes for `0001-25-1_4`."""
        text = request.messages[-1].text
        chunk = text.split("\n---\n")[-1].split("\n</")[0]
        empty = {"clue_quotes": [], "chunk_quotes": [], "truth_quotes": [], "reasoning": "It has no ships."}
        if "ships" in text:
            return empty
        is_bridge = "clue_for_the_bridge" in text
        clue = "Company B" if is_bridge or "opened a depot" not in text else "opened a depot"
        quote = "opened in Lyon, France" if 'id="0001-25-1_4"' in text else chunk
        truths = [truth for truth in ("Lyon, France", "$450 million") if truth in quote and not is_bridge]
        return empty | {"clue_quotes": [clue], "chunk_quotes": [quote], "truth_quotes": truths}

    def trial(run):
        """The task's own grader decides, as it would in a sandbox."""
        if run.solver:
            answer = {"answer": "450,000,000 dollars", "chunks": ["0002-25-1_1", "0001-25-2_0", "0001-25-1_3"]}
        elif "answer.json" in (run.task / "solution/solve.sh").read_text():
            answer = json.loads((run.task / "solution/answer.json").read_text())
        else:
            answer = None
        (run.folder / "answer.json").write_text(json.dumps(answer))
        (run.folder / "verifier").mkdir()
        reward = run.folder / "verifier/reward.json"
        files = [run.task / "tests/expected.json", run.folder / "answer.json", reward]
        subprocess.run([sys.executable, "-I", run.task / "tests/grade.py", *files], check=True, capture_output=True)
        return json.loads(reward.read_text())["reward"]

    world.agent("explorer", explorer)
    world.agent("bridger", bridger)
    world.agent("collector", collector)
    world.agent("solver")
    world.llm("verifier", verifier)
    world.trials(trial)
    # This seed draws a location and then a number.
    item = await world.run_one(example.research, {"company.json": {"ticker": "AAA", "name": "Alder", "seed": 7}})

    assert item.status == "done", item.reason
    messages = [turn.message for turn in world.turns("explorer")]
    assert "names a company (Alder Stores)" in messages[1]
    assert "has the exact year 2025" in messages[1]
    assert "no supporting chunk has the words 'Paris'" in messages[1]
    assert "question gives an answer away ('Lyon, France')" in messages[2]
    assert "does not support any clue" in messages[3]
    assert "gives an answer away" in world.turns("bridger")[1].message

    assert item.value["companies"] == ["AAA", "BBB"]
    assert item.value["evidence"] == [1, 1, 2, 1, 1, 1], "one more chunk states the third fact, and two were refused"
    instruction = item.files["task/instruction.md"]
    assert f"{FIRST['clues']}\n\n{BRIDGE['clue']} {SECOND['clues']}" in instruction
    assert "$450 million" not in instruction
    solver = json.loads(item.files["research.json"])["solver"]
    assert solver == {
        "reward": 1,
        "answer_right": 1,
        "final_answer_found": 1,
        "recall": 0.33,
        "precision": 0.67,
        "f1": 0.44,
    }
