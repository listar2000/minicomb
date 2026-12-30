"""What `minicomb show --json` prints."""

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from minicomb import LLM, Agent, CheckResult, Rubric, check, step
from minicomb.cli import main
from minicomb.cli.run_page import live_page
from minicomb.engine.record import Command, open_record
from minicomb.harbor import solve
from tests.support.fakes import FakeTrialRunner
from tests.support.world import score


@check
def is_long(ws):
    if len(ws.read("page.md")) < 9:
        yield "page.md is too short"


@dataclass(frozen=True)
class Votes:
    """A check of one's own that gives points, and does not say of how many."""

    name: str = "votes"

    async def judge(self, ws):
        return CheckResult(self.name, True, scores={"rain": 3})

    def at(self, folder):
        return self


@pytest.fixture
def show(world, capsys) -> Callable[..., Any]:
    def show(*arguments: str) -> Any:
        capsys.readouterr()
        assert main(["show", str(world.out), *arguments, "--json"]) == 0
        return json.loads(capsys.readouterr().out)

    return show


async def test_every_page_can_be_had_as_json(world, show):
    quality = Rubric(LLM("judge"), {"clear": "It is clear.", "true": "It is true."}, points=5, minimum_each=4)

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[is_long, quality], attempts=2)
        return {"title": "\u84bc\u9dfa", "problems": ["none"]}

    def write(reply):
        reply.write("page.md", "Rain." if reply.number == 1 else f"Rain falls {reply.number} times.")
        return "I wrote it."

    def judge(points: int) -> dict[str, Any]:
        quote = ("page.md", "Rain")
        return {"clear": score(points, quote, why="It names no place."), "true": score(5, quote)}

    world.agent("writer", write)
    world.llm("judge", [judge(2), judge(5)])
    items = {"heron": {}, "owl": {}}
    world.limits["at_once"] = 1
    await world.run(pipeline, items)

    run, item, attempt = show(), show("heron"), show("heron", "2")
    heron, owl = run["items"]
    no_items = dict.fromkeys(["waiting", "running", "done", "rejected", "failed"], 0)
    assert (run["phase"], run["counts"], run["resume"]) == ("ended", {**no_items, "rejected": 1, "done": 1}, None)
    assert (heron["status"], heron["reason"].partition(":")[0]) == (
        "rejected",
        "writer left problems after attempt 2 of 2",
    )
    (problem,) = heron["problems"]
    quote = {"points": 2, "of": 5, "needs": 4, "asks": "It is clear.", "quotes": 'page.md: "Rain"'}
    assert problem == {"why": "It names no place.", "criterion": "clear", "enough": False, **quote}
    assert [(item["attempts_used"], item["checks"][1]["scores"]["clear"]) for item in (heron, owl)] == [(2, 2), (2, 5)]
    assert owl["checks"][1]["out_of"] == 5
    assert (owl["returned"]["problems"], Path(owl["folders"]["results"]).name) == (["none"], "owl")

    assert {**item, **heron} == item, "an item has the same fields in both"
    assert (Path(item["folders"]["last-attempt"]) / "page.md").read_text() == "Rain falls 2 times."
    assert [(row["number"], row["status"], row["results"][0]["passed"]) for row in item["history"]] == [
        (1, "rejected", False),
        (2, "rejected", True),
    ]
    assert item["history"][1]["results"][1]["scores"] == {"clear": 2, "true": 5}
    assert item["spent_by"].keys() == {"writer", "judge"}

    assert item["checks"][1]["problems"] == item["problems"], "in a check too, a problem is an object"
    assert attempt.items() >= item["history"][1].items()
    assert [reply["agent"] for reply in attempt["replies"]] == ["writer", "judge"]
    (did,) = attempt["replies"][0]["did"]
    assert (did["text"], did["at"] >= attempt["started_at"]) == ("I wrote it.", True)
    nothing = {"count": 0, "first": []}
    changed = {"changed": {"count": 1, "first": ["page.md"]}} | dict.fromkeys(
        ["added", "deleted", "put_back", "left_out"], nothing
    )
    written, judged = (reply["files"] for reply in attempt["replies"])
    assert (written | changed, judged) == (written, None)
    assert written["commit"] == item["versions"][-1]["id"]
    assert item["versions"][-1]["part"] == 2, "the number of its row"


async def test_json_says_where_an_item_is_and_whether_something_is_left(world, show, capsys, monkeypatch):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[Votes()], attempts=2)
        await LLM("editor").ask("A title?")
        await Agent("painter").work(ws, "Paint it.", attempts=1)
        await solve(ws, Agent("solver"), times=2)

    seen: dict[str, Any] = {}

    def looks(name: str, value: Any = "Fine.") -> Callable[[Any], Any]:
        """A script that asks for the JSON while the item runs."""

        def script(_: Any) -> Any:
            seen[name] = show()
            return value

        return script

    async def run_and_tell(self, *arguments, on_ended, **named):
        on_ended(1)
        return await run_trials(self, *arguments, **named)

    run_trials = FakeTrialRunner.run
    monkeypatch.setattr(FakeTrialRunner, "run", run_and_tell)
    for agent in ("writer", "painter"):
        world.agent(agent, looks(agent))
    world.agent("solver")
    world.llm("editor", looks("editor"))
    world.trials(looks("trial", 1))
    command = Command(str(Path.cwd()), ("run", "guide.py:guide"))

    await world.interrupt(pipeline, {"heron": {}}, agent="painter")
    stopped = show()
    (heron,) = stopped["items"]
    assert (stopped["phase"], stopped["last_run"], heron["status"]) == ("ended", None, "waiting")
    at = {"step": "pipeline", "attempt": 1, "attempts": 1, "checking": False}
    assert heron["cut_off"] == at | {"agent": "painter"}

    await world.run(pipeline, {"heron": {}}, command=command)
    (writing,), (asking,), (waiting,) = (seen[name]["items"] for name in ("writer", "editor", "trial"))
    assert (seen["writer"]["phase"], seen["writer"]["ended_at"], seen["trial"]["resume"]) == ("live", None, None)
    assert writing["place"] == at | {"agent": "writer", "attempts": 2}
    assert asking["place"] == at | {"agent": "editor", "attempt": 0, "attempts": 0}
    assert (waiting["told"], waiting["waits_outside"]) == ("1 of 2 trials ended", True)

    run, item = show(), show("heron")
    assert (run["phase"], run["resume"]) == ("ended", None), "nothing is left"
    assert run["ended_at"] >= item["ended_at"] >= item["started_at"] >= run["started_at"]
    assert run["seconds"] >= run["last_run"]["seconds"]
    assert run["cost_usd"] > run["last_run"]["cost_usd"] > 0
    assert item["history"][0]["results"][0]["scores"] == {"rain": 3}
    assert [row["status"] for row in item["history"]] == ["done", "done", "stopped", "done", "done", "done"]
    (reply,) = item["history"][-1]["replies"]
    assert reply["told"] == "2 of 2 trials passed"
    assert [Path(folder).is_dir() for folder in show("heron", "6")["kept"]["service"]] == [True]

    capsys.readouterr()
    assert main(["show", str(world.out), "heron", "1"]) == 0
    assert "✓ votes 3 points" in capsys.readouterr().out


async def test_an_item_that_waits_for_trials_is_not_quiet_when_an_llm_is_asked_beside_them(world, show, monkeypatch):
    trials_run, asked = asyncio.Event(), asyncio.Event()
    seen = []

    async def run_and_tell(self, *arguments, on_ended, **named):
        return await run_trials(self, *arguments, **named)

    run_trials = FakeTrialRunner.run
    monkeypatch.setattr(FakeTrialRunner, "run", run_and_tell)

    async def trial(run):
        trials_run.set()
        await asked.wait()
        return 1

    def look(request):
        (heron,) = show()["items"]
        page = live_page(open_record(world.out).state(), time.time() + 1000, 80, 24)
        seen.append((heron["agent"], heron["waits_outside"], any("quiet" in line.plain for line in page)))
        return "Herons."

    async def name_it():
        await trials_run.wait()
        await LLM("namer").ask("A title?")
        asked.set()

    @step
    async def pipeline(ws):
        await asyncio.gather(solve(ws, Agent("solver"), times=2), name_it())

    world.agent("solver")
    world.trials(trial)
    world.llm("namer", look)
    item = await world.run_one(pipeline)
    assert item.status == "done", item.reason
    assert seen == [("namer", True, False)]
