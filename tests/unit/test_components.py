"""Filling in prompts and putting together task files with minicomb.components."""

import tomllib

import pytest

from minicomb import step
from minicomb.components import pack, prompts
from tests.support.world import write_files


async def test_a_step_can_fill_a_prompt_without_changing_its_values(world, tmp_path):
    (tmp_path / "item.md").write_text('{"name": "$name", "price": "$$$price"}')

    @step
    async def read(ws, prompt):
        item = {"name": "apple", "price": 5, "stock": 10}
        return prompt("item", item, name="$price")

    async def use(ws):
        prompt = prompts(tmp_path)
        assert await read(ws, prompt) == '{"name": "$price", "price": "$5"}'
        with pytest.raises(ValueError, match="missing values for price"):
            prompt("item", {"name": "apple"})

    await world.in_step(use)


@pytest.mark.parametrize(
    ("text", "values", "problem"),
    [("$count", {}, "count"), ("None", {"size": 2}, "size"), ("Pay $5", {}, r"\$")],
)
def test_a_bad_placeholder_or_value_names_the_prompt(tmp_path, text, values, problem):
    (tmp_path / "item.md").write_text(text)
    prompt = prompts(tmp_path)
    with pytest.raises(ValueError, match=rf"item.md.*{problem}"):
        prompt("item", **values)


async def test_pack_fills_only_the_template_and_keeps_the_values_intact(world, tmp_path):
    template = tmp_path / "template"
    write_files(template, {"instruction.md": "$request", "task.toml": 'name = "tasks/$name"\n'})
    value = 'Say "$name" 👋\x7f\nwith {braces} and a \\'

    async def use(ws):
        await pack(ws, template, "task", fill={"request": value, "name": value})
        assert await ws.read("task/instruction.md") == value
        assert tomllib.loads(await ws.read("task/task.toml"))["name"] == f"tasks/{value}"
        assert not await ws.exists("task/old")

        (template / "instruction.md").unlink()
        files = {"instruction.md": "finished", "solution": tmp_path / "scripts"}
        await pack(ws, template, "task", fill={"name": "one"}, files=files)
        assert await ws.read("task/instruction.md") == "$name"
        assert await ws.read("task/solution/solve.sh") == "echo $1"

    write_files(tmp_path / "scripts", {"solve.sh": "echo $1"})
    await world.in_step(use, {"task/old": "old", "finished": "$name"})


@pytest.mark.parametrize(
    ("task", "files"),
    [
        (".", {}),
        ("./", {}),
        ("task", {"solution": "task/draft"}),
        ("task", {"solution": "x/../task/draft"}),
        ("task", {"solution": "."}),
    ],
)
async def test_pack_requires_a_separate_task_folder(world, tmp_path, task, files):
    template = tmp_path / "template"
    write_files(template, {"instruction.md": "Write a greeting."})

    async def use(ws):
        before = await ws.hashes()
        with pytest.raises(ValueError, match="folder"):
            await pack(ws, template, task, files=files)
        assert await ws.hashes() == before

    await world.in_step(use, {"task/draft": "echo hello"})


@pytest.mark.parametrize(
    ("text", "fill", "problem"),
    [
        ('name = "$name"', {"extra": 1, "name": "one"}, "extra"),
        ('token = "${API_KEY}"', {}, r"API_KEY.*\$\$"),
        ("name =", {}, ".+"),
    ],
)
async def test_pack_reports_a_bad_task_template(world, tmp_path, text, fill, problem):
    template = tmp_path / "template"
    write_files(template, {"task.toml": text})

    async def use(ws):
        with pytest.raises(ValueError, match=rf"task.toml.*{problem}"):
            await pack(ws, template, "task", fill=fill)

    await world.in_step(use)
