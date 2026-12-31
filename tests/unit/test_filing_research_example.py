"""What the checks and the grader of the example `filing-research` decide, with two small invented companies."""

import json
import sys

import pytest

CLUES = "A company has a director who once taught. Last autumn it gave up several shops. It also got a depot."
QUESTION = "In which city is the depot?"
FILINGS = {
    "AAA": {
        "a-school": "Ms. Reed joined the board in 1998. She ran a school for nurses.",
        "a-stores": "We closed eleven stores in the third quarter.",
        "a-depot": "Our new warehouse is in Lyon, France, and opened in June.",
        "a-staff": "We employ 512 people.",
        "a-words": f"{CLUES} {QUESTION}",  # A search for these words finds this chunk first.
    },
    "BBB": {
        "b-office": "Our head office is in Lyon, France.",
        "b-loan": "We renewed our loan of $450 million in March.",
        "b-buyers": "Two customers bring in most of our sales.",
    },
}
FIRST = {
    "clues": CLUES,
    "question": QUESTION,
    "truth": "Lyon, France",
    "supporting_items": [{"chunk_id": name} for name in ("a-school", "a-stores", "a-depot")],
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
        lines = [json.dumps({"id": i, "text": f"Company: {ticker}\n---\n{text}"}) + "\n" for i, text in chunks.items()]
        for name in (f"{ticker}/chunks.jsonl", "everyone/all.jsonl"):
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            with (folder / name).open("a") as file:
                file.writelines(lines)
    monkeypatch.setattr(sys.modules["tool.try_draft"], "FIRST", 1)  # There are fewer chunks than hits on a page.
    return pipeline


@pytest.mark.parametrize(
    ("changed", "told"),
    [
        ({}, ""),
        ({"clues": "Alder Stores opened a depot."}, "names a company (Alder Stores)"),
        ({"clues": "It got a depot in 2025."}, "has the exact year 2025"),
        ({"truth": "Paris"}, "no supporting chunk has the words 'Paris'"),
        ({"question": "Is the depot in Lyon?"}, "question gives an answer away ('Lyon, France')"),
        ({"supporting_items": [{"chunk_id": "b-office"}]}, "b-office is not a chunk of this company"),
        ({"supporting_items": [{"chunk_id": "a-depot"}] * 2}, "names one twice"),
        ({"clues": CLUES.replace("taught", "ran a school for nurses")}, "finds chunk a-school as hit 1"),
    ],
)
async def test_the_checks_refuse_clues_that_lead_nowhere_or_tell_too_much(problems, example, changed, told):
    checks = sys.modules["checks"]
    usable = checks.clues_can_be_used.bind(file="clues.json", tickers=["AAA"], kind="location")

    found = await problems(
        {"clues.json": FIRST | changed}, usable, checks.one_search_is_not_enough.bind(file="clues.json")
    )

    assert told in found and bool(told) == bool(found)


@pytest.mark.parametrize(
    ("clue", "chunk", "told"),
    [
        ("The city of the depot is also where Company B has its office.", "b-office", ""),
        ("The city of the depot is also where Company B has its office.", "missing", "is not a chunk"),
        ("The city of the depot is where Company B has its staff.", "a-staff", "has to lead to another company"),
        ("Company B has its office in Lyon, too.", "b-office", "gives an answer away"),
        ("Birch Foods has its office in the same city.", "b-office", "names a company (Birch Foods)"),
    ],
)
async def test_a_bridge_leads_to_another_company_and_does_not_name_it(problems, example, clue, chunk, told):
    bridge = sys.modules["checks"].bridge_can_be_used.bind(file="b.json", tickers=["AAA"], solved=("Lyon, France",))

    found = await problems({"b.json": {"clue": clue, "chunk_id": chunk}}, bridge)

    assert told in found and bool(told) == bool(found)


@pytest.mark.parametrize(
    ("text", "answer", "given"),
    [
        ("It got $0.45 billion.", "$450 million", True),
        ("It got $450 thousand.", "$450 million", False),
        ("It closed on 7 July.", "July 7", True),
        ("It opened in 2027.", "7", False),
    ],
)
def test_an_answer_is_given_away_in_any_form(example, text, answer, given):
    assert sys.modules["checks"].gives_away(text, answer) is given


@pytest.mark.parametrize(
    ("kind", "truth", "right", "wrong"),
    [
        (
            "number",
            "$600 million",
            ["600 million", "USD 0.6 billion", "$600M", "$.6bn"],
            ["$600", "600%", "\u20ac600 million", "$300 million", "600 miles"],
        ),
        ("number", "$.90", ["$0.90", "0.9 dollars"], ["$90", "$.09"]),
        ("number", "8.3%", ["8.3 percent", "8.30%"], ["8.8%", "$8.3"]),
        ("date", "July 7, 2025", ["2025-07-07", "7 July 2025"], ["2025", "July 2025", "July 8, 2025", "July 7, 2024"]),
        ("date", "2025", ["2025", "third quarter of 2025"], ["2024", "soon"]),
        ("location", "Brooklyn, Ohio", ["Brooklyn", "Brooklyn, OH, USA"], ["Brooklyn, New York", "Cleveland, Ohio"]),
        ("location", "London, England", ["the city of London", "London, UK"], ["Lyon, France", ""]),
    ],
)
def test_the_grader_takes_other_forms_of_the_truth_and_nothing_else(example, kind, truth, right, wrong):
    grade = sys.modules["grade"]
    for answer in [truth, *right, *wrong]:
        assert grade.same(truth, answer, kind) is (answer not in wrong), answer
    expected = {"truth": truth, "kind": kind, "facts": [["1"], ["2"]], "answer_chunks": ["2"]}
    assert grade.score(expected, {"answer": truth, "chunks": ["1", "2"]})["reward"] == 1
    assert grade.score(expected, {"answer": truth, "chunks": ["1"]})["reward"] == 0, "no cited chunk states the answer"
    assert grade.score(expected, {"answer": wrong[0], "chunks": ["1", "2"]})["reward"] == 0


@pytest.mark.parametrize(
    ("kind", "vague"),
    [
        (
            "date",
            ["third quarter of 2025", "early 2026", "Q3 2025", "fiscal 2025", "mid-June 2025", "2024-25", "soon"],
        ),
        ("number", ["$5 to $7 million", "many", "July 7, 2025"]),
    ],
)
def test_a_truth_of_which_the_grader_would_compare_only_a_part_is_refused(example, kind, vague):
    assert [text for text in vague if sys.modules["grade"].is_readable(text, kind)] == []
