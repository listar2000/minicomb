"""The examples still run on this version of minicomb, with scripted agents in place of real ones."""

import importlib
import json
from pathlib import Path

from tests.support.world import score

EXAMPLES = Path(__file__).parents[2] / "examples"
QUOTE = "It does not guarantee that only one client is acting as a leader."


async def test_cloud_task_sourcing_goes_on_until_the_checks_and_the_judge_are_content(world, monkeypatch):
    example = EXAMPLES / "cloud-task-sourcing"
    monkeypatch.syspath_prepend(example)
    pipeline = importlib.import_module("pipeline")
    seed = json.loads((example / "seeds/leader-lease/seed.json").read_text())
    step = {"happens": "The old leader writes.", "source": "sources/leader.md", "quote": QUOTE}
    task = dict.fromkeys(("title", "goal", "setup", "trouble", "first_fix", "grading"), "A text.")
    criteria = ("clear", "true", "hard", "buildable", "gradable")
    uses = [["dynamodb", "iam-enforcement"], ["dynamodb"], ["dynamodb"]]

    def researcher(turn):
        attempt = len(world.turns("researcher"))
        idea = {"answer": "It can write.", "story": [step] * 3, "open_questions": []}
        turn.write("idea.json", json.dumps(idea | {"task": task | {"uses": uses[attempt - 1]}}))
        turn.write("README.md", "A summary.")
        turn.write("sources/leader.md", QUOTE.replace(" ", "\n") if attempt > 1 else QUOTE)

    def judge(turn):
        points = 1 if len(world.turns("judge")) == 1 else 3
        return {name: score(points, ("sources/leader.md", QUOTE), why="Too easy.") for name in criteria}

    world.agent("researcher", researcher)
    world.agent("judge", judge)
    item = await world.run_one(pipeline.find_task, {"seed.json": seed})

    assert item.status == "done", item.reason
    assert item.value == {"task": "A text.", "attempts": 3}
    after = [turn.message for turn in world.turns("researcher")][1:]
    assert "nothing is refused" in after[0], "the emulator cannot do what the task needs"
    assert "Too easy." in after[1]
