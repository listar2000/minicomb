"""What all examples have in common. Whether one works, only a run with real models shows."""

import re
import tomllib
from pathlib import Path

import pytest
from harbor.models.task.config import TaskConfig

from minicomb import step
from minicomb.engine.inputs import read_entries
from minicomb.engine.step import needs_of
from minicomb.patterns import covers
from minicomb.settings import load_settings

EXAMPLES = Path(__file__).parents[2] / "examples"
MADE = {"runs", "tasks", "ideas"}
"""Folders for what somebody made with the examples."""
each_example = pytest.mark.parametrize("name", sorted(page.parent.name for page in EXAMPLES.glob("*/pipeline.py")))


@each_example
def test_the_command_in_the_readme_of_an_example_fits_its_inputs(name, load_example):
    page = (EXAMPLES / name / "README.md").read_text()
    [pipeline] = re.findall(r"^minicomb run pipeline\.py:(\w+) -i inputs\.json$", page, re.MULTILINE)
    assert read_entries([], [], EXAMPLES / name / "inputs.json", needs_of(getattr(load_example(name), pipeline)))


@pytest.mark.parametrize("title", ["Course Enrollment", "Заказы", "P/L " * 100])
@pytest.mark.parametrize(
    ("name", "pipeline"),
    [
        ("business-apps", "build_app"),
        ("business-sql", "make_task"),
        ("feature-rebuilding", "rebuild_feature"),
        ("office-work", "office_work"),
    ],
)
async def test_each_task_of_an_example_is_delivered_under_a_name_of_its_own(world, load_example, name, pipeline, title):
    module, names = load_example(name), []

    @step
    async def two_tasks(ws):
        for instruction in ("Count the students.", "Count the teachers."):
            await ws.write("task/instruction.md", instruction)
            names.append(await module.folder_name(ws, title))

    await world.run_one(two_tasks)

    assert len(set(names)) == 2
    assert all(len(name) < 60 and covers(getattr(module, pipeline).writes, f"{name}/task.toml") for name in names)


@each_example
def test_the_readme_of_an_example_follows_the_template(name):
    def headings(page: Path) -> list[str]:
        return re.findall(r"^## (.+)$", page.read_text(), re.MULTILINE)

    page = EXAMPLES / name / "README.md"
    assert headings(page) == headings(EXAMPLES / "TEMPLATE.md")
    settings = load_settings(EXAMPLES / name / "minicomb.toml")
    roles = (*settings.agents.values(), *settings.llms.values(), *settings.deciders.values())
    models = {role.model for role in roles}
    assert [model for model in sorted(models) if f"`{model}`" not in page.read_text()] == []


def test_the_examples_make_tasks_in_the_latest_format_of_harbor():
    """Harbor accepts older versions too, and a missing one, so nothing else would notice. An example can also write
    `task.toml` in its code, or show it to an agent."""
    latest, wrong = TaskConfig().schema_version, []
    for file in EXAMPLES.rglob("*"):
        if file.suffix not in (".md", ".py", ".toml") or MADE.intersection(file.relative_to(EXAMPLES).parts):
            continue
        text = file.read_text()
        if file.name == "task.toml":
            versions = {tomllib.loads(text).get("schema_version")}
        else:
            versions = set(re.findall(r'schema_version = \\?"([\d.]+)', text))
        if versions - {latest}:
            wrong.append(f"{file.relative_to(EXAMPLES)}: {versions}")
    assert not wrong, f'Write `schema_version = "{latest}"` there.'
