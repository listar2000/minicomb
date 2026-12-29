"""Make a business request, a messy database and the right query from a blueprint, and turn them into a Harbor task."""

import json
import tomllib
from pathlib import Path

from checks import (
    database_keeps_the_rules,
    deliverable_fits,
    in_order,
    parts,
    query_runs,
    second_copy_tells_right_from_wrong,
    second_script,
)
from grade import run

from minicomb import LLM, Agent, Reject, Rubric, step, verify
from minicomb.harbor import noop_fails, oracle_passes, solution_fails, solve, valid

HERE = Path(__file__).parent
TASK = HERE / "task"
JUDGES = tomllib.loads((HERE / "judges.toml").read_text())
SCHEMAS = json.loads((HERE / "schemas.json").read_text())

author, judge, solver = LLM("author"), LLM("judge"), Agent("solver")


@step(needs="blueprint.json", makes=["task/", "record.json"])
async def make_task(ws, tries=4) -> dict:
    # Stages 2 to 5 of the recipe. Like the recipe, they drop what is not good enough and repair nothing.
    await request(ws)
    await database(ws)
    (await verify(ws, [database_keeps_the_rules])).require()
    await query(ws)
    scores = await verify(ws, [query_runs, judges(ws.json("blueprint.json"))])
    scores.require()

    # From here on it is ours: a task whose tests run the query. These drafts may be corrected.
    await until(deliverable, ws, deliverable_fits)
    await until(second_copy, ws, second_copy_tells_right_from_wrong)
    await pack(ws)
    wrong = solution_fails("wrong.sh", task="task")
    gates = [valid.at("task"), (oracle_passes.at("task"), noop_fails.at("task"), wrong)]
    (await verify(ws, gates)).require()
    trials = await solve(ws.at("task"), solver, times=tries, replacements=2)

    ws.write_json(
        "record.json",
        {
            "blueprint": ws.json("blueprint.json"),
            "request": ws.read("request.txt"),
            "scores": {result.name: result.scores for result in scores.results if result.scores},
            "solver": {"passed": trials.passes, "of": trials.valid},
        },
    )
    return {"request": ws.read("request.txt"), "solver": f"{trials.passes} of {trials.valid}"}


@step(needs="blueprint.json", makes="request.txt")
async def request(ws):
    ws.write("request.txt", (await author.ask(prompt(ws, "request"))).strip())


@step(needs="request.txt", makes="database.sql")
async def database(ws):
    ws.write("database.sql", code(await author.ask(prompt(ws, "database", "request.txt"))))


@step(needs="database.sql", makes="query.sql")
async def query(ws):
    ws.write("query.sql", code(await author.ask(prompt(ws, "query", "request.txt", "database.sql"))))


def judges(blueprint) -> tuple[Rubric, ...]:
    """The five judges. Each of their 15 scores has to be at least 3 of 4."""
    return tuple(
        Rubric(
            judge,
            JUDGES["scores"][each["scores"]],
            name=f"{name}_judge",
            instruction=each["instruction"].strip().format(**blueprint),
            points=4,
            minimum_each=3,
            reading=each["reading"],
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


@step(needs="query.sql", makes="deliverable.json")
async def deliverable(ws, problems):
    columns, rows = run(ws.read("database.sql"), ws.read("query.sql"))
    result = "\n".join(map(str, [columns, *rows]))
    ask = prompt(ws, "deliverable", "request.txt", "database.sql", "query.sql", result=result)
    ask += correction(ws, "deliverable.json", problems)
    ws.write_json("deliverable.json", await author.ask(ask, schema=SCHEMAS["deliverable"]))


@step(needs="deliverable.json", makes="second_copy.json")
async def second_copy(ws, problems):
    ask = prompt(ws, "second_copy", "request.txt", "database.sql", "query.sql", "deliverable.json")
    ask += correction(ws, "second_copy.json", problems)
    ws.write_json("second_copy.json", await author.ask(ask, schema=SCHEMAS["second_copy"]))


@step(needs="second_copy.json", makes=["task/", "wrong.sh"])
async def pack(ws):
    told = ws.json("deliverable.json")
    settled = "".join(f"\n- {each}" for each in told["settled"])
    ws.copy(TASK, "task")
    ws.write(
        "task/instruction.md",
        ws.read("task/instruction.md").format(
            request=ws.read("request.txt"),
            columns="\n".join(f"{n}. `{each['name']}`: {each['holds']}" for n, each in enumerate(told["columns"], 1)),
            order=told["order"].strip() or "The rows can come in any order.",
            settled=f"\nTo settle what the request leaves open:\n{settled}\n" if settled else "",
        ),
    )
    # Without the four headers, which say what the distractors are.
    first = "\n\n".join(parts(ws.read("database.sql"))) + "\n"
    ws.write("task/environment/database.sql", first)
    ws.write("task/tests/first.sql", first)
    ws.write("task/tests/second.sql", second_script(ws) + "\n")
    ws.copy("query.sql", "task/tests/reference.sql")
    ws.copy(HERE / "grade.py", "task/tests/grade.py")
    if in_order(ws):
        ws.write("task/tests/test.sh", ws.read("task/tests/test.sh").replace("grade.py", "grade.py --in-order"))
    answer = "#!/bin/sh\ncat > /app/query.sql <<'END_OF_QUERY'\n{}\nEND_OF_QUERY\n"
    ws.write("task/solution/solve.sh", answer.format(ws.read("query.sql")))
    ws.write("wrong.sh", answer.format(ws.json("second_copy.json")["wrong_queries"][0]["query"]))


def prompt(ws, name, *files, **more) -> str:
    """`prompts/<name>.md` with the blueprint, and with files of the workspace under their names without the ending."""
    texts = {Path(file).stem: ws.read(file) for file in files}
    return (HERE / f"prompts/{name}.md").read_text().format(**ws.json("blueprint.json"), **texts, **more)


def correction(ws, name, problems) -> str:
    if not problems:
        return ""
    listed = "\n".join(f"- {problem}" for problem in problems)
    return f"\n\nYour last draft was:\n{ws.read(name)}\n\nIt has these problems:\n{listed}\n\nGive it again, corrected."


def code(reply: str) -> str:
    """The reply without the fence that models like to put around code."""
    lines = reply.strip().splitlines()
    return "\n".join(lines[1:-1] if lines[0].startswith("```") else lines) + "\n"
