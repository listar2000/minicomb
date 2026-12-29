"""What `minicomb show --json` prints."""

import json
import re
from pathlib import Path
from typing import Any

from minicomb import LLM, Agent, Rubric, check, step
from minicomb.cli import main
from tests.support.world import score

ROOT = Path(__file__).parents[2]


@check
def is_long(ws):
    if len(ws.read("page.md")) < 9:
        yield "page.md is too short"


async def test_every_page_can_be_had_as_json(world, capsys):
    quality = Rubric(LLM("judge"), {"clear": "It is clear.", "true": "It is true."}, points=5, minimum_each=4)

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[is_long, quality], attempts=2)
        return {"title": "\u84bc\u9dfa"}

    def write(turn):
        turn.write("page.md", "Rain." if turn.number == 1 else f"Rain falls {turn.number} times.")
        return "I wrote it."

    def judge(points: int) -> dict[str, Any]:
        quote = ("page.md", "Rain")
        return {"clear": score(points, quote, why="It names no place."), "true": score(5, quote)}

    def show(*arguments: str) -> dict[str, Any]:
        assert main(["show", str(world.out), *arguments, "--json"]) == 0
        return json.loads(capsys.readouterr().out)

    world.agent("writer", write)
    world.llm("judge", [judge(2), judge(5)])
    items = {"heron": {}, "owl": {}}
    world.limits["at_once"] = 1
    await world.run(pipeline, items)

    run, item, attempt = show(), show("heron"), show("heron", "2")
    heron, owl = run["items"]
    assert (run["status"], run["counts"], run["resume"]) == ("ended", {"rejected": 1, "done": 1}, None)
    assert (heron["status"], heron["reason"]) == ("rejected", "writer left problems after attempt 2 of 2")
    (problem,) = heron["problems"]
    quote = {"points": 2, "of": 5, "needs": 4, "asks": "It is clear.", "quotes": 'page.md: "Rain"'}
    assert problem == {"found": "It names no place.", "criterion": "clear", "enough": False, **quote}
    assert [(item["attempts_used"], item["checks"][1]["scores"]["clear"]) for item in (heron, owl)] == [(2, 2), (2, 5)]
    assert owl["checks"][1]["out_of"] == 5
    assert (owl["returned"], Path(owl["results"]).name) == ({"title": "\u84bc\u9dfa"}, "owl")

    assert {**item, **heron} == item, "an item has the same fields in both"
    assert (Path(item["last_attempt"]) / "page.md").read_text() == "Rain falls 2 times."
    assert [(row["number"], row["status"], row["checks"][0]["passed"]) for row in item["history"]] == [
        (1, "rejected", False),
        (2, "rejected", True),
    ]
    assert item["history"][1]["checks"][1]["scores"] == {"clear": 2, "true": 5}
    assert item["spent_by"].keys() == {"writer", "judge"}

    assert attempt.items() >= item["history"][1].items()
    assert [turn["agent"] for turn in attempt["turns"]] == ["writer", "judge"]
    assert attempt["turns"][0]["did"] == [{"text": "I wrote it."}]
    assert attempt["files"] == item["last_attempt"]
    assert show("heron", "1")["files"] is None, "the record keeps only those of the last attempt"

    documented = set(
        re.findall(r"`(\w+)`", (ROOT / "docs/cli.md").read_text().split("## As JSON")[1].split("\n## ")[0])
    )
    named_by_the_run = {"heron", "writer", "judge", "clear", "true", "title"}
    assert _names([run, item, attempt]) - named_by_the_run <= documented | {"done", "rejected"}


def _names(value: Any) -> set[str]:
    """The names of all fields in a JSON value."""
    if isinstance(value, dict):
        return set(value).union(*map(_names, value.values()))
    return set().union(*map(_names, value)) if isinstance(value, list) else set()
