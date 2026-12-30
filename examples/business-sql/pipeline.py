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
from minicomb.harbor import noop_fails, oracle_passes, solution_fails, solve, valid

HERE = Path(__file__).parent
JUDGES = tomllib.loads((HERE / "judges.toml").read_text())
SCHEMAS = json.loads((HERE / "schemas.json").read_text())

author, judge, solver = LLM("author"), LLM("judge"), Agent("solver")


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
    await pack(ws)
    wrong = solution_fails("wrong.sh", task="task")
    gates = [valid.at("task"), (oracle_passes.at("task"), noop_fails.at("task"), wrong)]
    (await verify(ws, gates)).require()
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


@step(writes="request.txt")
async def request(ws):
    await ws.write("request.txt", (await author.ask(await prompt(ws, "request"))).strip())


@step(writes="database.sql")
async def database(ws):
    await ws.write("database.sql", code(await author.ask(await prompt(ws, "database", "request.txt"))))


@step(writes="query.sql")
async def query(ws):
    await ws.write("query.sql", code(await author.ask(await prompt(ws, "query", "request.txt", "database.sql"))))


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
    columns, rows = run(await ws.read("database.sql"), await ws.read("query.sql"))
    result = "\n".join(map(str, [columns, *rows]))
    ask = await prompt(ws, "deliverable", "request.txt", "database.sql", "query.sql", result=result)
    ask += await correction(ws, "deliverable.json", problems)
    await ws.write_json("deliverable.json", await author.ask(ask, schema=SCHEMAS["deliverable"]))


@step(writes="second_copy.json")
async def second_copy(ws, problems):
    ask = await prompt(ws, "second_copy", "request.txt", "database.sql", "query.sql", "deliverable.json")
    ask += await correction(ws, "second_copy.json", problems)
    await ws.write_json("second_copy.json", await author.ask(ask, schema=SCHEMAS["second_copy"]))


@step(writes=["task/", "wrong.sh"])
async def pack(ws):
    told, second = await ws.json("deliverable.json"), await ws.json("second_copy.json")
    first, right = await ws.read("database.sql"), await ws.read("query.sql")
    await ws.copy(HERE / "task")
    settled = "".join(f"\n- {each}" for each in told["settled"])
    instruction = (await ws.read("task/instruction.md")).format(
        request=await ws.read("request.txt"),
        columns="\n".join(f"{n}. `{each['name']}`: {each['holds']}" for n, each in enumerate(told["columns"], 1)),
        order=told["order"].strip() or "The rows can come in any order.",
        settled=f"\nTo settle what the request leaves open:\n{settled}\n" if settled else "",
    )
    await ws.write("task/instruction.md", instruction)
    await ws.write("task/environment/database.sql", by_name(first))
    await ws.write("task/tests/first.sql", by_name(first))
    await ws.write("task/tests/second.sql", by_name(second_script(first, second)))
    await ws.write("task/tests/reference.sql", right)
    await ws.copy(HERE / "grade.py", "task/tests/grade.py")
    if in_order(told):
        test = await ws.read("task/tests/test.sh")
        await ws.write("task/tests/test.sh", test.replace("grade.py", "grade.py --in-order"))
    answer = "#!/bin/sh\ncat > /app/query.sql <<'END_OF_QUERY'\n{}\nEND_OF_QUERY\n"
    await ws.write("task/solution/solve.sh", answer.format(right))
    await ws.write("wrong.sh", answer.format(second["wrong_queries"][0]["query"]))


async def prompt(ws, name, *files, **more) -> str:
    """`prompts/<name>.md` with the blueprint, and with files of the workspace under their names without the ending."""
    texts = {Path(file).stem: await ws.read(file) for file in files}
    return (HERE / f"prompts/{name}.md").read_text().format(**await ws.json("blueprint.json"), **texts, **more)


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
