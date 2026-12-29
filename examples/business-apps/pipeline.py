"""Turn the description of a business app into a working copy of it, and into tasks for somebody who operates it."""

import asyncio
import json
import random
from datetime import date
from pathlib import Path

from checks import fits_the_database, loads, packaged, scripts_run, serves_its_interface, verifier_runs

from minicomb import Agent, Reject, json_matches, step, unchanged
from minicomb.harbor import noop_fails, oracle_passes, solution_fails, solve, valid

HERE = Path(__file__).parent

author = Agent("author")  # It has no table in the settings, so it uses [agent.default].
solver = Agent("solver")

proven = [
    packaged,
    valid.at("task"),
    (oracle_passes.at("task"), noop_fails.at("task"), solution_fails("near-miss.sh", task="task")),
]


@step(needs="scenario.json", makes=["tasks/", "report.json"])
async def build_app(ws, requests: int = 10, max_failed: float = 0.1, trials: int = 2, at_once: int = 5) -> dict:
    draw_day_and_names(ws)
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
        ws.copy(copy.path / "task", f"tasks/{name}")
        return {"name": name, "kept": True, **made}

    asked = ws.json("requests.json")["requests"]
    tasks = await asyncio.gather(*(outcome(number, request) for number, request in enumerate(asked, 1)))
    if not ws.exists("tasks/"):
        raise Reject("not one of the tasks could be proven", problems=[task["why"] for task in tasks])

    records = ws.json("loaded.json")["records"]
    report = {
        "tables": len(records),
        "records": sum(records.values()),
        "functions": len(ws.json("interface.json")["functions"]),
        "lines_of_code": len(ws.read("app/server.py").splitlines()),
        "tasks": tasks,
    }
    ws.write_json("report.json", report)
    kept = [task for task in tasks if task["kept"]]
    return report | {"tasks": f"{len(kept)} of {len(tasks)}", "repaired": sum(task["repaired"] for task in kept)}


def draw_day_and_names(ws):
    """Left to itself, the author gives every app the same day and the same people. An app always gets the same draw."""
    chance = random.Random(ws.read("scenario.json"))
    # A working day, and not around the turn of the year.
    today = date.fromisocalendar(chance.choice([2025, 2026]), chance.randint(3, 50), chance.randint(1, 5))
    first_names, surnames = ((HERE / "names.txt").read_text()).splitlines()
    people = {"first_names": chance.sample(first_names.split(), 50), "surnames": chance.sample(surnames.split(), 80)}
    ws.write_json("day-and-names.json", {"today": today.isoformat(), **people})


@step(needs=["scenario.json", "day-and-names.json"], makes="requests.json")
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
        makes="requests.json",
        until=[unchanged(ws, *ws.files()), json_matches("requests.json", wanted)],
    )


@step(makes=["app/", "loaded.json"])
async def build_database(ws, max_failed: float):
    ws.copy(HERE / "app", "app")
    for name in ("schema", "data"):
        given = [file for file in ws.files() if file != "loaded.json"]  # The check `loads` writes that one.
        await author.work(
            ws,
            prompt(name),
            makes=f"app/{name}.sql",
            until=[unchanged(ws, *given), loads.bind(file=f"{name}.sql", max_failed=max_failed)],
        )


@step(makes=["interface.json", "app/server.py"])
async def build_functions(ws):
    ws.copy(HERE / "interface.schema.json", "interface.schema.json")
    await author.work(
        ws,
        prompt("interface"),
        makes="interface.json",
        until=[
            unchanged(ws, *ws.files()),
            json_matches("interface.json", json.loads(ws.read("interface.schema.json"))),
            fits_the_database,
        ],
    )
    await author.work(
        ws, prompt("server"), makes="app/server.py", until=[unchanged(ws, *ws.files()), serves_its_interface]
    )


@step(makes="task/")
async def make_task(ws, name: str, request: dict, trials: int) -> dict:
    ws.write("request.md", "\n".join([request["text"], *answer_wanted(request.get("report"))]) + "\n")
    app, today = ws.json("requests.json")["app"], ws.json("day-and-names.json")["today"]
    ws.write_json("about.json", {"name": name, "app": app, "today": today})
    ws.copy(HERE / "task/tests", "tests")
    as_before = unchanged(ws, *ws.files())

    # Whoever writes the solution does not see the verifier, so when both agree, the request was clear.
    other = ws.fork()
    await asyncio.gather(
        author.work(ws, prompt("verifier"), makes="tests/verify.py", until=[as_before, verifier_runs]),
        author.work(
            other, prompt("solution"), makes=["solution/solve.sh", "near-miss.sh"], until=[as_before, scripts_run]
        ),
    )
    ws.adopt(other, "solution/", "near-miss.sh")

    same_app = unchanged(ws, "app/", "about.json")
    repair = await author.work(
        ws, prompt("repair"), until=[same_app, verifier_runs, scripts_run, *proven], attempts=1, check_first=True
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
