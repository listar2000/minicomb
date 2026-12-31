"""The prompts, task files and groups of checks that a pipeline gets from minicomb.components."""

import tomllib

import pytest

from minicomb import step
from minicomb.components import pack, prompts, proven
from tests.support.world import write_files


async def test_a_step_can_fill_a_prompt_without_changing_its_values(world, tmp_path):
    (tmp_path / "ask.md").write_text('{"name": "$name", "price": "$$$price"}')

    @step
    async def read(ws, ask):
        return ask("ask", name="$price", price=5)

    async def use(ws):
        assert await read(ws, prompts(tmp_path)) == '{"name": "$price", "price": "$5"}'

    await world.in_step(use)


@pytest.mark.parametrize(
    ("text", "values", "problem"),
    [("$count", {}, "count"), ("None", {"size": 2}, "size"), ("Pay $5", {}, r"\$")],
)
def test_a_bad_placeholder_or_value_names_the_prompt(tmp_path, text, values, problem):
    (tmp_path / "ask.md").write_text(text)
    ask = prompts(tmp_path)
    with pytest.raises(ValueError, match=rf"ask.md.*{problem}"):
        ask("ask", **values)


async def test_pack_fills_only_the_template_and_keeps_the_values_intact(world, tmp_path):
    template = tmp_path / "template"
    write_files(template, {"instruction.md": "$request", "task.toml": 'name = "tasks/$name"\n'})
    value = 'Say "$name"\nwith {braces} and a \\'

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


@pytest.mark.parametrize(("task", "files"), [(".", {}), ("task", {"solution": "task/draft"})])
async def test_pack_refuses_to_replace_the_workspace_or_a_source(world, tmp_path, task, files):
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
    [('name = "$name"', {"extra": 1, "name": "one"}, "extra"), ('name = "$name"', {}, "name"), ("name =", {}, ".+")],
)
async def test_pack_reports_a_bad_task_template(world, tmp_path, text, fill, problem):
    template = tmp_path / "template"
    write_files(template, {"task.toml": text})

    async def use(ws):
        with pytest.raises(ValueError, match=rf"task.toml.*{problem}"):
            await pack(ws, template, "task", fill=fill)

    await world.in_step(use)


@pytest.mark.parametrize("wrong", ["typo.sh", ["typo.sh", "wrong/"]])
def test_proven_groups_all_the_solutions_after_valid(wrong):
    first, group = proven("task", wrong=wrong)
    assert (first.name, first.sees) == ("valid", ("task/",))
    assert isinstance(group, tuple)
    names = ["typo.sh"] if isinstance(wrong, str) else wrong
    assert [(check.name, check.sees) for check in group] == [
        ("oracle_passes", ("task/",)),
        ("noop_fails", ("task/",)),
        *(("solution_fails", (name, "task")) for name in names),
    ]
