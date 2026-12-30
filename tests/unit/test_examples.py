"""The examples still run on this version of minicomb, with scripted agents in place of real ones."""

import json
import re
import tomllib
from pathlib import Path

import pytest
from harbor.models.task.config import TaskConfig

from minicomb.settings import load_settings
from tests.support.world import score

EXAMPLES = Path(__file__).parents[2] / "examples"
QUOTE = "It does not guarantee that only one client is acting as a leader."


async def test_cloud_task_sourcing_goes_on_until_the_checks_and_the_judge_are_content(world, load_example):
    example = EXAMPLES / "cloud-task-sourcing"
    pipeline = load_example("cloud-task-sourcing")
    world.limits["attempts"] = load_settings(example / "minicomb.toml").run.attempts
    seed = json.loads((example / "seeds/leader-lease/seed.json").read_text())
    emulator = (example / "emulator.json").read_text()
    task = dict.fromkeys(("title", "goal", "setup", "trouble", "first_fix", "grading"), "A text.")
    criteria = ("clear", "true", "hard", "buildable", "gradable")

    def researcher(reply):
        attempt = len(world.replies("researcher"))
        quote = "Only one client is ever acting as a leader." if attempt == 1 else QUOTE
        step = {"happens": "The old leader writes.", "source": "sources/leader.md", "quote": quote}
        uses = ["dynamodb", "iam-enforcement"] if attempt == 2 else ["dynamodb"]
        idea = {"answer": "It can write.", "story": [step] * 3, "open_questions": [], "task": task | {"uses": uses}}
        reply.write("emulator.json", emulator.replace("false", "true"))
        reply.write("idea.json", json.dumps(idea))
        reply.write("README.md", "A summary.")
        reply.write("sources/leader.md", "https://example.com/leader\n" + QUOTE.replace(" ", "\n"))

    def judge(reply):
        points = 1 if len(world.replies("judge")) == 1 else 3
        return {name: score(points, ("sources/leader.md", QUOTE), why="Too easy.") for name in criteria}

    world.agent("researcher", researcher)
    world.agent("judge", judge)
    item = await world.run_one(pipeline.find_task, {"seed.json": seed})

    assert item.status == "done", item.reason
    assert item.value == {"task": "A text.", "attempts": 4}
    assert sorted(item.files) == ["README.md", "idea.json", "sources/leader.md"]
    after = [reply.message for reply in world.replies("researcher")][1:]
    assert "which is not in sources/leader.md" in after[0]
    assert "nothing is refused" in after[1], "the emulator cannot do what the task needs, whatever the agent wrote"
    assert "Too easy." in after[2]


@pytest.mark.parametrize("name", sorted(page.parent.name for page in EXAMPLES.glob("*/pipeline.py")))
def test_the_readme_of_an_example_follows_the_template(name):
    def headings(page: Path) -> list[str]:
        return re.findall(r"^## (.+)$", page.read_text(), re.MULTILINE)

    page = EXAMPLES / name / "README.md"
    assert headings(page) == headings(EXAMPLES / "TEMPLATE.md")
    settings = load_settings(EXAMPLES / name / "minicomb.toml")
    models = {role.model for role in (*settings.agents.values(), *settings.llms.values())}
    assert [model for model in sorted(models) if f"`{model}`" not in page.read_text()] == []


def test_the_examples_make_tasks_in_the_latest_format_of_harbor():
    """Harbor accepts older versions too, and a missing one, so nothing else would notice. An example can also write
    `task.toml` in its code, or show it to an agent."""
    latest, wrong = TaskConfig().schema_version, []
    for file in EXAMPLES.rglob("*"):
        if file.suffix not in (".md", ".py", ".toml") or "runs" in file.relative_to(EXAMPLES).parts:
            continue
        text = file.read_text()
        if file.name == "task.toml":
            versions = {tomllib.loads(text).get("schema_version")}
        else:
            versions = set(re.findall(r'schema_version = \\?"([\d.]+)', text))
        if versions - {latest}:
            wrong.append(f"{file.relative_to(EXAMPLES)}: {versions}")
    assert not wrong, f'Write `schema_version = "{latest}"` there.'
