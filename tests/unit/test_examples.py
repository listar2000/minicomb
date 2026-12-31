"""What all examples have in common. Whether one works, only a run with real models shows."""

import re
import tomllib
from pathlib import Path

import pytest
from harbor.models.task.config import TaskConfig

from minicomb import FileProblem
from minicomb.components import name_task
from minicomb.engine.inputs import read_entries
from minicomb.engine.step import needs_of
from minicomb.patterns import covers
from minicomb.settings import load_settings

EXAMPLES = Path(__file__).parents[2] / "examples"
MADE = {"runs", "tasks", "ideas"}
"""Folders for what somebody made with the examples."""
each_example = pytest.mark.parametrize("name", sorted(page.parent.name for page in EXAMPLES.glob("*/pipeline.py")))


@each_example
def test_the_command_in_the_readme_of_an_example_fits_its_inputs(name, load_example, tmp_path):
    page = (EXAMPLES / name / "README.md").read_text()
    [pipeline] = re.findall(r"^minicomb run pipeline\.py:(\w+) -i inputs\.json$", page, re.MULTILINE)
    inputs = EXAMPLES / name / "inputs.json"
    if not inputs.is_file():
        [example] = re.findall(r"^```json\n(.+)\n```", page, re.MULTILINE)
        inputs = tmp_path / "inputs.json"
        inputs.write_text(example)
        (tmp_path / "inputs/mine").mkdir(parents=True)
    assert read_entries([], [], inputs, needs_of(getattr(load_example(name), pipeline)))


@pytest.mark.parametrize(
    ("name", "pipeline", "task", "title", "prefix"),
    [
        ("business-apps", "build_app", "task", "03-Pay Claim", "task-03-pay-claim"),
        ("business-sql", "make_task", "quiz", "Course Enrollment", "task-course-enrollment"),
        ("feature-rebuilding", "rebuild_feature", "task", "Заказы", "task"),
        ("filing-research", "research", "task", "filings", "task-filings"),
        ("office-work", "office_work", "task", "A" * 44 + " B", "task-" + "a" * 44),
        ("terminal-tasks", "terminal_task", "task", "terminal", "task-terminal"),
    ],
)
async def test_the_examples_keep_tasks_with_the_same_title_apart(
    world, load_example, name, pipeline, task, title, prefix
):
    writes = getattr(load_example(name), pipeline).writes

    async def two_tasks(ws):
        with pytest.raises(FileProblem, match=task):
            await name_task(ws, title, task=task)

        names = set()
        for instruction in ("Count the students.", "Count the teachers."):
            await ws.write(f"{task}/instruction.md", instruction)
            folder = await name_task(ws, title, task=task)
            assert re.fullmatch(rf"{prefix}-[0-9a-f]{{8}}", folder)
            assert covers(writes, f"{folder}/task.toml")
            names.add(folder)
        assert len(names) == 2

    await world.in_step(two_tasks)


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
