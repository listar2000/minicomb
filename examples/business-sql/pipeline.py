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
from minicomb.components import name_task, pack, prompts
from minicomb.components.harbor import proven
from minicomb.harbor import solve

HERE = Path(__file__).parent
JUDGES = tomllib.loads((HERE / "judges.toml").read_text())
SCHEMAS = json.loads((HERE / "schemas.json").read_text())

author, judge, solver = LLM("author"), LLM("judge"), Agent("solver")
prompt = prompts(HERE / "prompts")


@step(input="blueprint.json", writes=["task-*/", "record.json"])
async def make_task(ws, tries=4) -> dict:
    # Stages 2 to 5 of the recipe. Like the recipe, they drop what is not good enough and repair nothing.
    await request(ws)
    await database(ws)
    (await verify(ws, [database_keeps_the_rules])).require()
    await query(ws)
    blueprint = await ws.json("blueprint.json")
    report = await verify(ws, [query_runs, judges(blueprint)])  # The judges form a tuple, so they run together.
    report.require()

    # From here on it is ours: a task whose tests run the query. These drafts may be corrected.
    await draft_until_right(deliverable, ws, deliverable_fits)
    await draft_until_right(second_copy, ws, second_copy_tells_right_from_wrong)
    await build_task(ws)
    (await verify(ws, proven("task", wrong="wrong"))).require()
    trials = await solve(ws.at("task"), solver, times=tries, replacements=2)

    asked = await ws.read("request.txt")
    await ws.copy("task", await name_task(ws, blueprint["topic"]))
    scores = {result.name: result.scores for result in report.results if result.scores}
    outcome = {"passed": trials.passes, "of": trials.valid}
    record = {"blueprint": blueprint, "request": asked, "scores": scores, "solver": outcome}
    await ws.write_json("record.json", record)
    return {"request": asked, "solver": f"{trials.passes} of {trials.valid}"}


@step(writes="request.txt")
async def request(ws):
    await ws.write("request.txt", (await author.ask(await prompt_with(ws, "request"))).strip())


@step(writes="database.sql")
async def database(ws):
    await ws.write("database.sql", code(await author.ask(await prompt_with(ws, "database", "request.txt"))))


@step(writes="query.sql")
async def query(ws):
    await ws.write("query.sql", code(await author.ask(await prompt_with(ws, "query", "request.txt", "database.sql"))))


def judges(blueprint) -> tuple[Rubric, ...]:
    """In `judges.toml` each judge has a table and can share a set of scores with other judges.
    Each of the 15 scores across the five judges must reach at least 3 of 4."""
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


async def draft_until_right(draft, ws, check, drafts=3):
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
    """List the answer's columns in order, say how to sort the rows and settle what the request leaves open."""
    columns, rows = run(await ws.read("database.sql"), await ws.read("query.sql"))
    result = "\n".join(map(str, [columns, *rows]))
    message = await prompt_with(ws, "deliverable", "request.txt", "database.sql", "query.sql", result=result)
    message += await correction(ws, "deliverable.json", problems)
    await ws.write_json("deliverable.json", await author.ask(message, schema=SCHEMAS["deliverable"]))


@step(writes="second_copy.json")
async def second_copy(ws, problems):
    message = await prompt_with(ws, "second_copy", "request.txt", "database.sql", "query.sql", "deliverable.json")
    message += await correction(ws, "second_copy.json", problems)
    await ws.write_json("second_copy.json", await author.ask(message, schema=SCHEMAS["second_copy"]))


@step(writes=["task/", "wrong/"])
async def build_task(ws):
    told, second = await ws.json("deliverable.json"), await ws.json("second_copy.json")
    first = await ws.read("database.sql")
    settled = "".join(f"\n- {each}" for each in told["settled"])
    fill = {
        "request": await ws.read("request.txt"),
        "columns": "\n".join(f"{n}. `{each['name']}`: {each['holds']}" for n, each in enumerate(told["columns"], 1)),
        "order": told["order"].strip() or "The rows can come in any order.",
        "settled": f"\nTo settle what the request leaves open:\n{settled}\n" if settled else "",
    }
    files = {"solution/query.sql": "query.sql", "tests/reference.sql": "query.sql", "tests/grade.py": HERE / "grade.py"}
    await pack(ws, HERE / "task", "task", fill=fill, files=files)
    # The original headers and table order give away which tables are distractors.
    await ws.write("task/environment/database.sql", by_name(first))
    await ws.copy("task/environment/database.sql", "task/tests/first.sql")
    await ws.write("task/tests/second.sql", by_name(second_script(first, second)))
    if in_order(told):
        test = await ws.read("task/tests/test.sh")
        await ws.write("task/tests/test.sh", test.replace("grade.py", "grade.py --in-order"))
    await ws.copy("task/solution/solve.sh", "wrong/solve.sh")
    await ws.write("wrong/query.sql", second["wrong_queries"][0]["query"])


async def prompt_with(ws, name, *files, **more) -> str:
    """`prompts/<name>.md` with the blueprint, and with files of the workspace under their names without the ending."""
    texts = {Path(file).stem: await ws.read(file) for file in files}
    return prompt(name, await ws.json("blueprint.json"), **texts, **more)


async def correction(ws, name, problems) -> str:
    if not problems:
        return ""
    draft = await ws.read(name)
    listed = "\n".join(f"- {problem}" for problem in problems)
    return f"\n\nYour last draft was:\n{draft}\n\nIt has these problems:\n{listed}\n\nGive it again, corrected."


def code(reply: str) -> str:
    """The reply without the fence that models like to put around code."""
    lines = reply.strip().split("\n")
    return "\n".join(lines[1:-1] if lines[0].startswith("```") else lines) + "\n"
