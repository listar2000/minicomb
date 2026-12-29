"""`examples/filing-research` from a company to a graded task, with scripted agents and two small invented companies."""

import json
import subprocess
import sys

import pytest

FILINGS = {
    "AAA": {
        "0001-25-1_0": "Form: 10-K\n---\nMs. Reed joined the board in 1998. She ran a school for nurses.",
        "0001-25-1_1": "Form: 10-K\n---\nWe closed eleven stores in the third quarter.",
        "0001-25-1_2": "Form: 10-K\n---\nOur new warehouse is in Lyon, France, and opened in June.",
        "0001-25-1_3": "Form: 10-K\n---\nWe employ 512 people.",
        "0001-25-1_4": "Form: 10-K\n---\nWe thank our friends in Lyon, France.",
        # It has the words of the second part, so that a search for them finds this chunk first.
        "0001-25-1_5": "Form: 10-K\n---\nThe city of the depot is also where Company B has its office. It depends on "
        "few buyers. In spring it got more time for its debt. How large is this debt?",
        "0001-25-2_0": "Form: 8-K, EX-99.1\n---\nThe company opened a warehouse in Lyon, France.",
        "0001-25-3_0": "Form: 10-Q\n---\nWe opened all eleven stores again.",
    },
    "BBB": {
        "0002-25-1_0": "Form: 10-K\n---\nOur head office is in Lyon, France.",
        "0002-25-1_1": "Form: 10-K\n---\nWe renewed our loan of $450 million in March.",
        "0002-25-1_2": "Form: 10-K\n---\nTwo customers bring in most of our sales.",
        "0002-25-1_3": "Form: 10-K\n---\nWe bought back shares for $450 million.",
        # The same for the first part.
        "0002-25-1_4": "Form: 10-K\n---\nA company has a director who once taught. It gave up several shops last "
        "autumn. It also got a depot. In which city is the depot?",
        "0002-25-2_0": "Form: 8-K\n---\nThe bank gave us two more years for $450 million.",
    },
}
FIRST = {
    "clues": "A company has a director who once taught. Last autumn it gave up several shops. It also got a depot.",
    "question": "In which city is the depot?",
    "truth": "Lyon, France",
    "supporting_items": [{"chunk_id": f"0001-25-1_{n}", "reasoning": "It says so."} for n in range(3)],
}
BRIDGE = {
    "clue": "The city of the depot is also where Company B has its office.",
    "chunk_id": "0002-25-1_0",
    "reasoning": "Both are in the same city.",
}
SECOND = {
    "clues": "Company B depends on few buyers. In spring it got more time for its debt.",
    "question": "How large is this debt?",
    "truth": "$450 million",
    "supporting_items": [{"chunk_id": f"0002-25-1_{n}", "reasoning": "It says so."} for n in (1, 2)],
}


@pytest.fixture
def example(monkeypatch, tmp_path, load_example):
    """The example's pipeline, reading the invented filings."""
    pipeline, folder = load_example("filing-research"), tmp_path / "corpus"
    corpus = sys.modules["corpus"]
    monkeypatch.setattr(corpus, "CORPUS", folder)
    monkeypatch.setattr(corpus, "EVERYONE", folder / "everyone")
    monkeypatch.setattr(
        corpus, "COMPANIES", {"AAA": {"name": "Alder Stores, Inc."}, "BBB": {"name": "Birch Foods Corp."}}
    )
    for ticker, chunks in FILINGS.items():
        lines = [json.dumps({"id": i, "text": f"Company: {ticker}\n{text}"}) + "\n" for i, text in chunks.items()]
        for name in (f"{ticker}/chunks.jsonl", "everyone/all.jsonl"):
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            with (folder / name).open("a") as file:
                file.writelines(lines)
    monkeypatch.setattr(sys.modules["tool.try_draft"], "FIRST", 1)  # There are fewer chunks than hits on a page.
    return pipeline


async def test_each_check_sends_back_what_it_is_there_to_refuse_and_the_finished_task_grades(world, example):
    world.limits["attempts"] = 5
    world.arguments["trials"] = 1

    solver_cites = "0002-25-2_0"  # Only the search for the words of the truth finds this chunk.

    def explorer(turn):
        if turn.chat == 3:
            bridge_again = [SECOND["supporting_items"][0], {"chunk_id": BRIDGE["chunk_id"], "reasoning": "It says so."}]
            draft = SECOND | {"supporting_items": bridge_again} if turn.number == 1 else SECOND
            return turn.write("hop-2/clues.json", json.dumps(draft))
        assert not (turn.reading / "BBB").exists(), "the explorer has the filings of one company only"
        if turn.chat == 2:
            return turn.write("hop-1/clues.json", json.dumps(FIRST))
        clues = FIRST["clues"]
        drafts = [
            FIRST | {"clues": "Alder Stores opened a depot in 2025.", "truth": "Paris"},
            FIRST | {"question": "Is the depot in Lyon?"},
            FIRST | {"clues": clues.replace("taught", "ran a school for nurses")},
            FIRST | {"clues": clues.replace("a depot", "a depot for its ships")},
            FIRST | {"clues": clues.replace("Last autumn it", "It")},
        ]
        turn.write("hop-1/clues.json", json.dumps(drafts[turn.number - 1]))

    def bridger(turn):
        assert not (turn.reading / "AAA").exists(), "the bridge has to lead to another company"
        clue = "Company B has its office in Lyon, France, too." if turn.number == 1 else BRIDGE["clue"]
        turn.write("hop-2/bridge.json", json.dumps(BRIDGE | {"clue": clue}))

    def collector(turn):
        file = turn.message.split("Write `")[1].split("`")[0]
        found = {"hop-1/also-2.json": ["0001-25-3_0"], "hop-1/also-3.json": ["0001-25-1_3", "invented"]}
        turn.write(file, json.dumps([{"chunk_id": i, "reasoning": "The same."} for i in found.get(file, [])]))

    def verifier(request):
        """It quotes the chunk's own words, but finds no ships and invents quotes for `0001-25-1_3`. The stores that
        opened again contradict the clue, unless it says when they were closed."""
        text = request.messages[-1].text
        chunk = text.split("\n---\n")[-1].split("\n</")[0]
        empty = {"clue_quotes": [], "chunk_quotes": [], "truth_quotes": [], "contradicts": [], "reasoning": "No."}
        if "ships" in text:
            return empty
        if "opened all eleven" in chunk:
            return empty | {"contradicts": [] if "Last autumn" in text else [chunk]}
        if "clue_for_the_bridge" in text:
            return empty | {"clue_quotes": ["Company B"], "chunk_quotes": [chunk]}
        about = text.split("<the_clue_that_the_original_supports>")[-1]
        parts = ("it gave up", "It gave up", "It also got", "Company B depends", "it got more")
        clue = next(part for part in parts if part in about)
        quote = "invented" if 'id="0001-25-1_3"' in text else chunk
        truths = [truth for truth in ("Lyon, France", "$450 million") if truth in chunk]
        if any(words in chunk for words in ("thank our friends", "bought back")):
            truths = []
        return empty | {"clue_quotes": [clue], "chunk_quotes": [quote], "truth_quotes": truths}

    def trial(run):
        """The task's own grader decides, as it would in a sandbox."""
        if run.solver:
            answer = {"answer": "450,000,000 dollars", "chunks": [solver_cites, "0001-25-2_0", "0001-25-1_3"]}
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
    assert (
        "finds chunk 0001-25-1_0 as hit 1: 'A company has a director who once ran a school for nurses.'" in messages[3]
    )
    assert "does not support any clue" in messages[4]
    assert "chunk 0001-25-3_0 says ['We opened all eleven stores again.']" in messages[5], "a second round"
    assert "the bridge's chunk, 0002-25-1_0, must not be a supporting chunk" in messages[7]
    assert "gives an answer away" in world.turns("bridger")[1].message

    assert item.value["companies"] == ["AAA", "BBB"]
    assert item.value["evidence"] == [1, 1, 2, 1, 2, 1], (
        "others state the third and the fifth fact, and the rest failed"
    )
    instruction = item.files["task/instruction.md"]
    assert f"{FIRST['clues']}\n\n{BRIDGE['clue']} {SECOND['clues']}" in instruction
    assert "$450 million" not in instruction
    expected = json.loads(item.files["task/tests/expected.json"])
    assert expected["answer_chunks"] == ["0002-25-1_1", "0002-25-2_0"], "not the one where the amount is another"
    solver = json.loads(item.files["research.json"])["solver"]
    assert solver == {
        "reward": 1,
        "answer_right": 1,
        "final_answer_found": 1,
        "recall": 0.33,
        "precision": 0.67,
        "f1": 0.44,
    }
