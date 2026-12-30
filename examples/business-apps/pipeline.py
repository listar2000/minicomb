"""Turn the description of a business app into a working copy of it, and into tasks for somebody who operates it."""

import asyncio
import random
from datetime import date
from pathlib import Path

from checks import fits_the_database, loads, packaged, scripts_run, serves_its_interface, verifier_runs

from minicomb import Agent, Reject, json_matches, step
from minicomb.harbor import noop_fails, oracle_passes, solution_fails, solve, valid

HERE = Path(__file__).parent

author = Agent("author")  # It has no table in the settings, so it uses [agent.default].
solver = Agent("solver")

proven = [
    packaged,
    valid.at("task"),
    (oracle_passes.at("task"), noop_fails.at("task"), solution_fails("near-miss.sh", task="task")),
]


@step(writes=["tasks/", "report.json"])
async def build_app(ws, requests: int = 10, max_failed: float = 0.1, trials: int = 2, at_once: int = 5) -> dict:
    await draw_day_and_names(ws)
    await write_requests(ws, requests)
    await build_database(ws, max_failed)
    await build_functions(ws)

    slots = asyncio.Semaphore(at_once)

    async def outcome(number: int, request: dict) -> dict:
        copy, name = ws.fork(), f"{number:02}-{request['name']}"
        try:
            async with slots:
                made = await make_task(copy, name, request, trials)
        except Reject as rejection:
            return {"name": name, "kept": False, "why": str(rejection)}
        await ws.copy("task", f"tasks/{name}", of=copy)
        return {"name": name, "kept": True, **made}

    asked = (await ws.json("requests.json"))["requests"]
    tasks = await asyncio.gather(*(outcome(number, request) for number, request in enumerate(asked, 1)))
    if not await ws.exists("tasks/"):
        raise Reject("not one of the tasks could be proven", problems=[task["why"] for task in tasks])

    records = (await ws.json("loaded.json"))["records"]
    report = {
        "tables": len(records),
        "records": sum(records.values()),
        "functions": len((await ws.json("interface.json"))["functions"]),
        "lines_of_code": len((await ws.read("app/server.py")).splitlines()),
        "tasks": tasks,
    }
    await ws.write_json("report.json", report)
    kept = [task for task in tasks if task["kept"]]
    return report | {"tasks": f"{len(kept)} of {len(tasks)}", "repaired": sum(task["repaired"] for task in kept)}


async def draw_day_and_names(ws):
    """Left to itself, the author gives every app the same day and the same people. An app always gets the same draw."""
    chance = random.Random(await ws.read("scenario.json"))
    # A working day, and not around the turn of the year.
    today = date.fromisocalendar(chance.choice([2025, 2026]), chance.randint(3, 50), chance.randint(1, 5))
    first_names, surnames = (HERE / "names.txt").read_text().splitlines()
    people = {"first_names": chance.sample(first_names.split(), 50), "surnames": chance.sample(surnames.split(), 80)}
    await ws.write_json("day-and-names.json", {"today": today.isoformat(), **people})


@step
async def write_requests(ws, count: int):
    text = {"type": "string", "minLength": 1}
    request = {
        "type": "object",
        "required": ["name", "text"],
        "properties": {
            "name": {"type": "string", "pattern": "^[a-z0-9]+(-[a-z0-9]+)*$"},
            "text": text,
            "report": {"type": "object", "minProperties": 1, "additionalProperties": text},
        },
    }
    wanted = {
        "type": "object",
        "required": ["app", "requests"],
        "properties": {
            "app": text,
            "requests": {"type": "array", "minItems": count, "maxItems": count, "items": request},
        },
    }
    await author.work(
        ws,
        prompt("requests").replace("{count}", str(count)),
        writes="requests.json",
        until=[json_matches("requests.json", wanted)],
    )


@step
async def build_database(ws, max_failed: float):
    await ws.copy(HERE / "app")
    for name in ("schema", "data"):
        file = f"{name}.sql"
        await author.work(ws, prompt(name), writes=f"app/{file}", until=[loads.bind(file=file, max_failed=max_failed)])


@step
async def build_functions(ws):
    await ws.copy(HERE / "interface.schema.json")
    in_format = json_matches("interface.json", await ws.json("interface.schema.json"))
    await author.work(ws, prompt("interface"), writes="interface.json", until=[in_format, fits_the_database])
    await author.work(ws, prompt("server"), writes="app/server.py", until=[serves_its_interface])


@step(writes="task/")
async def make_task(ws, name: str, request: dict, trials: int) -> dict:
    await ws.write("request.md", "\n".join([request["text"], *answer_wanted(request.get("report"))]) + "\n")
    app, today = (await ws.json("requests.json"))["app"], (await ws.json("day-and-names.json"))["today"]
    await ws.write_json("about.json", {"name": name, "app": app, "today": today})
    await ws.copy(HERE / "task/tests", "tests")

    # Whoever writes the solution does not see the verifier, so when both agree, the request was clear.
    given, scripts = ["app/", "request.md", "about.json"], ["solution/solve.sh", "near-miss.sh"]
    await asyncio.gather(
        author.work(ws, prompt("verifier"), sees=[*given, "tests/"], writes="tests/verify.py", until=[verifier_runs]),
        author.work(ws, prompt("solution"), sees=given, writes=scripts, until=[scripts_run]),
    )
    repair = await author.work(
        ws,
        prompt("repair"),
        writes=["request.md", "tests/verify.py", *scripts],
        until=[verifier_runs, scripts_run, *proven],
        attempts=1,
        check_first=True,
    )
    tried = await solve(ws.at("task"), solver, times=trials, allow_fewer=True)
    return {"repaired": repair.attempts > 0, "solver_passed": tried.passes, "solver_trials": tried.valid}


def answer_wanted(report: dict | None) -> list[str]:
    if not report:
        return []
    fields = [f"- `{field}`: {meaning}" for field, meaning in report.items()]
    return ["", "Write the answer to `/work/answer.json`, as a JSON object with these fields:", "", *fields]


def prompt(name: str) -> str:
    return (HERE / f"prompts/{name}.md").read_text()
