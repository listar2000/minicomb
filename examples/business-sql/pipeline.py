"""Make a business request, a messy database and the right query from a blueprint, and turn them into a Harbor task."""

import json
import tomllib
from pathlib import Path

from checks import (
    by_name,
    database_keeps_the_rules,
    deliverable_fits,
    in_order,
    query_runs,
    second_copy_tells_right_from_wrong,
    second_script,
)
from grade import run

from minicomb import LLM, Agent, Reject, Rubric, step, verify
from minicomb.components import pack, prompts
from minicomb.components.harbor import proven
from minicomb.harbor import solve

HERE = Path(__file__).parent
JUDGES = tomllib.loads((HERE / "judges.toml").read_text())
SCHEMAS = json.loads((HERE / "schemas.json").read_text())

SUBJECT = ("industry_sector", "topic")
SQL = ("sql_complexity", "sql_concept", "sql_task_type")
STYLE = ("instruction_style", "linguistic_register", "politeness_level")

author, judge, solver = LLM("author"), LLM("judge"), Agent("solver")
prompt = prompts(HERE / "prompts")


@step(writes=["task/", "record.json"])
async def make_task(ws, tries=4) -> dict:
    # Stages 2 to 5 of the recipe. Like the recipe, they drop what is not good enough and repair nothing.
    await request(ws)
    await database(ws)
    (await verify(ws, [database_keeps_the_rules])).require()
    await query(ws)
    scores = await verify(ws, [query_runs, judges(await ws.json("blueprint.json"))])
    scores.require()

    # From here on it is ours: a task whose tests run the query. These drafts may be corrected.
    await until(deliverable, ws, deliverable_fits)
    await until(second_copy, ws, second_copy_tells_right_from_wrong)
    await build_task(ws)
    (await verify(ws, proven("task", wrong="wrong"))).require()
    trials = await solve(ws.at("task"), solver, times=tries, replacements=2)

    asked = await ws.read("request.txt")
    await ws.write_json(
        "record.json",
        {
            "blueprint": await ws.json("blueprint.json"),
            "request": asked,
            "scores": {result.name: result.scores for result in scores.results if result.scores},
            "solver": {"passed": trials.passes, "of": trials.valid},
        },
    )
    return {"request": asked, "solver": f"{trials.passes} of {trials.valid}"}


async def concepts(ws, *more) -> dict[str, str]:
    blueprint = await ws.json("blueprint.json")
    return {name: blueprint[name] for name in ("data_quality_concept", "knowledge_concept", *more)}


@step(writes="request.txt")
async def request(ws):
    ask = prompt("request", **await concepts(ws, *STYLE, *SUBJECT, *SQL, "sql_task_concept"))
    await ws.write("request.txt", (await author.ask(ask)).strip())


@step(writes="database.sql")
async def database(ws):
    ask = prompt("database", request=await ws.read("request.txt"), **await concepts(ws, *SUBJECT))
    await ws.write("database.sql", code(await author.ask(ask)))


@step(writes="query.sql")
async def query(ws):
    ask = prompt(
        "query",
        request=await ws.read("request.txt"),
        database=await ws.read("database.sql"),
        **await concepts(ws, *SQL),
    )
    await ws.write("query.sql", code(await author.ask(ask)))


def judges(blueprint) -> tuple[Rubric, ...]:
    """The five judges. Each of their 15 scores has to be at least 3 of 4."""
    return tuple(
        Rubric(
            judge,
            JUDGES["scores"][each["scores"]],
            name=f"{name}_judge",
            instruction=(each["instruction"] + "\n" + JUDGES["setting"]).strip().format(**blueprint),
            points=4,
            minimum_each=3,
            sees=each["sees"],
        )
        for name, each in JUDGES["judge"].items()
    )


async def until(draft, ws, check, drafts=3):
    """Have `draft` make its file, and make it again with what `check` finds."""
    problems = []
    for _ in range(drafts):
        await draft(ws, problems)
        report = await verify(ws, [check])
        if report.passed:
            return
        problems = list(report.problems)
    raise Reject(f"{draft.name} was still wrong after {drafts} drafts", problems=problems)


@step(writes="deliverable.json")
async def deliverable(ws, problems):
    first, right = await ws.read("database.sql"), await ws.read("query.sql")
    columns, rows = run(first, right)
    ask = prompt(
        "deliverable",
        request=await ws.read("request.txt"),
        database=first,
        query=right,
        result="\n".join(map(str, [columns, *rows])),
        **await concepts(ws),
    )
    ask += await correction(ws, "deliverable.json", problems)
    await ws.write_json("deliverable.json", await author.ask(ask, schema=SCHEMAS["deliverable"]))


@step(writes="second_copy.json")
async def second_copy(ws, problems):
    ask = prompt(
        "second_copy",
        request=await ws.read("request.txt"),
        database=await ws.read("database.sql"),
        query=await ws.read("query.sql"),
        deliverable=await ws.read("deliverable.json"),
        **await concepts(ws),
    )
    ask += await correction(ws, "second_copy.json", problems)
    await ws.write_json("second_copy.json", await author.ask(ask, schema=SCHEMAS["second_copy"]))


@step(writes=["task/", "wrong/"])
async def build_task(ws):
    told, second = await ws.json("deliverable.json"), await ws.json("second_copy.json")
    first = await ws.read("database.sql")
    settled = "".join(f"\n- {each}" for each in told["settled"])
    columns = "\n".join(f"{n}. `{each['name']}`: {each['holds']}" for n, each in enumerate(told["columns"], 1))
    await pack(
        ws,
        HERE / "task",
        "task",
        fill={
            "request": await ws.read("request.txt"),
            "columns": columns,
            "order": told["order"].strip() or "The rows can come in any order.",
            "settled": f"\nTo settle what the request leaves open:\n{settled}\n" if settled else "",
        },
        files={
            "solution/query.sql": "query.sql",
            "tests/reference.sql": "query.sql",
            "tests/grade.py": HERE / "grade.py",
        },
    )
    await ws.write("task/environment/database.sql", by_name(first))
    await ws.copy("task/environment/database.sql", "task/tests/first.sql")
    await ws.write("task/tests/second.sql", by_name(second_script(first, second)))
    if in_order(told):
        test = await ws.read("task/tests/test.sh")
        await ws.write("task/tests/test.sh", test.replace("grade.py", "grade.py --in-order"))
    await ws.copy("task/solution/solve.sh", "wrong/solve.sh")
    await ws.write("wrong/query.sql", second["wrong_queries"][0]["query"])


async def correction(ws, name, problems) -> str:
    if not problems:
        return ""
    listed = "\n".join(f"- {problem}" for problem in problems)
    draft = await ws.read(name)
    return f"\n\nYour last draft was:\n{draft}\n\nIt has these problems:\n{listed}\n\nGive it again, corrected."


def code(reply: str) -> str:
    """The reply without the fence that models like to put around code."""
    lines = reply.strip().split("\n")
    return "\n".join(lines[1:-1] if lines[0].startswith("```") else lines) + "\n"
