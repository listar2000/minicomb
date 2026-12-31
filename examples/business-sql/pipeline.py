"""Make a business request, a messy database and the right query from a blueprint, and turn them into a Harbor task."""

import hashlib
import json
import re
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

from minicomb import LLM, Agent, Reject, Rubric, SettingsError, step, verify
from minicomb.components import pack, prompts
from minicomb.components.harbor import harden, proven
from minicomb.harbor import solve

HERE = Path(__file__).parent
JUDGES = tomllib.loads((HERE / "judges.toml").read_text())
SCHEMAS = json.loads((HERE / "schemas.json").read_text())

author, judge, solver = LLM("author"), LLM("judge"), Agent("solver")
investigator, reviser = Agent("investigator"), Agent("reviser")
ask = prompts(HERE / "prompts")


@step(input="blueprint.json", writes=["task-*/", "record.json"])
async def make_task(ws, tries=4, rounds=1) -> dict:
    if rounds < 1:
        raise SettingsError("Set pipeline.rounds to at least 1 to try the task")
    if rounds > 1 and tries < 2:
        raise SettingsError("Set pipeline.tries to at least 2 so a round can have both a pass and a failure")

    # Stages 2 to 5 of the recipe. Like the recipe, they drop what is not good enough and repair nothing.
    await request(ws)
    await database(ws)
    (await verify(ws, [database_keeps_the_rules])).require()
    await query(ws)
    report = await verify(ws, [query_runs, judges(await ws.json("blueprint.json"))])
    report.require()
    await finish_task(ws)

    scores = points(report)
    end = None
    if rounds == 1:
        trials = await solve(ws.at("task"), solver, times=tries, replacements=2)
        asked = await ws.read("request.txt")
    else:
        await ws.write_json("scores.json", scores)
        end = await harden(ws, solver, revise, judge=investigator, times=tries, rounds=rounds)
        trials = end.trials
        asked = await end.task.read("request.txt")
        scores = await end.task.json("scores.json")

    blueprint = await ws.json("blueprint.json")
    await ws.copy("task", await folder_name(ws, blueprint["topic"]))
    record = {
        "blueprint": blueprint,
        "request": asked,
        "scores": scores,
        "solver": {"passed": trials.passes, "of": trials.valid},
    }
    if end:
        record["rounds"] = history(end)
    await ws.write_json("record.json", record)
    return {"request": asked, "solver": f"{trials.passes} of {trials.valid}"}


async def folder_name(ws, title: str) -> str:
    """The name of the finished task in `task/`. Its end comes from the files, so equal titles do not clash."""
    words = re.findall(r"[a-z0-9]+", title.lower())
    files = json.dumps(await ws.at("task").hashes(), sort_keys=True)
    return "-".join(["task", *words])[:50].rstrip("-") + "-" + hashlib.sha256(files.encode()).hexdigest()[:8]


async def revise(ws, reminder, now):
    blueprint = await ws.json("blueprint.json")
    if await ws.exists("to_find.txt"):
        reminder += "\n\nHere is the previous round's list of things to find.\n" + await ws.read("to_find.txt")
        await ws.remove("to_find.txt")
    work = await reviser.work(
        ws,
        ask("harder", blueprint, reminder=reminder),
        sees="deliverable.json",
        writes=["request.txt", "database.sql", "query.sql", "to_find.txt"],
        reading={"trials": now.trials.logs},
        until=[database_keeps_the_rules, query_runs, judges(blueprint)],
    )
    await ws.write("request.txt", (await ws.read("request.txt")).strip())
    faults = [
        f"Judge on the previous task, {trial}: {reason['why']}"
        for trial, reason in (now.why or {}).items()
        if reason["cause"] == "task"
    ]
    await finish_task(ws, faults)
    await ws.write_json("scores.json", points(work.report))


async def finish_task(ws, faults=()):
    await until(deliverable, ws, deliverable_fits, faults)
    await until(second_copy, ws, second_copy_tells_right_from_wrong, faults)
    await build_task(ws)
    (await verify(ws, proven("task", wrong="wrong"))).require()


def points(report):
    return {result.name: result.scores for result in report.results if result.scores}


def history(now):
    rounds = []
    while now:
        causes = {name: reason["cause"] for name, reason in (now.why or {}).items()}
        rounds.append({"number": now.number, "passed": now.trials.passes, "of": now.trials.valid, "causes": causes})
        now = now.before
    return rounds[::-1]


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


async def until(draft, ws, check, faults, drafts=3):
    """Have `draft` make its file, and make it again with what `check` finds."""
    problems = ()
    for _ in range(drafts):
        await draft(ws, [*faults, *problems])
        report = await verify(ws, [check])
        if report.passed:
            return
        problems = report.problems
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
    await ws.write("task/environment/database.sql", by_name(first))
    await ws.copy("task/environment/database.sql", "task/tests/first.sql")
    await ws.write("task/tests/second.sql", by_name(second_script(first, second)))
    if in_order(told):
        test = await ws.read("task/tests/test.sh")
        await ws.write("task/tests/test.sh", test.replace("grade.py", "grade.py --in-order"))
    await ws.copy("task/solution/solve.sh", "wrong/solve.sh")
    await ws.write("wrong/query.sql", second["wrong_queries"][0]["query"])


async def prompt(ws, name, *files, **more) -> str:
    """`prompts/<name>.md` with the blueprint, and with files of the workspace under their names without the ending."""
    texts = {Path(file).stem: await ws.read(file) for file in files}
    text = ask(name, await ws.json("blueprint.json"), **texts, **more)
    if name in ("deliverable", "second_copy") and await ws.exists("to_find.txt"):
        text += "\n" + ask(f"{name}_revision", to_find=await ws.read("to_find.txt"))
    return text


async def correction(ws, name, problems) -> str:
    if not problems:
        return ""
    draft = await ws.read(name)
    listed = "\n".join(f"- {problem}" for problem in problems)
    if await ws.exists("to_find.txt"):
        return f"""

Here is the last draft of {name}. It may be from before the revision.
{draft}

Write it for the revised task above. Fix the following problems where they still apply.
{listed}

Keep the solution and the judge's reasons out of the analyst's instructions."""
    return f"\n\nYour last draft was:\n{draft}\n\nIt has these problems:\n{listed}\n\nGive it again, corrected."


def code(reply: str) -> str:
    """The reply without the fence that models like to put around code."""
    lines = reply.strip().split("\n")
    return "\n".join(lines[1:-1] if lines[0].startswith("```") else lines) + "\n"
