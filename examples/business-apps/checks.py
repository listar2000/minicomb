"""What code can decide about an app and its tasks. Whatever an agent wrote runs in a sandbox."""

import json
import re
from contextlib import asynccontextmanager
from pathlib import Path

from minicomb import Workspace, check, open_sandbox

HERE = Path(__file__).parent
MOST_SHOWN = 20


@asynccontextmanager
async def app_in_sandbox(ws: Workspace):
    """A sandbox with app/ and tests/ where a finished task has them."""
    async with open_sandbox() as sandbox:
        await sandbox.upload(ws.at("app").path, "/srv/app")
        if ws.exists("tests/"):
            await sandbox.upload(ws.at("tests").path, "/tests")
        yield sandbox


@check(keeps="loaded.json")
async def loads(ws: Workspace, file: str, max_failed: float):
    """At most a share of `max_failed` of the statements in app/`file` fail. No other record is lost, no table empty."""
    async with app_in_sandbox(ws) as sandbox:
        built = await sandbox.exec("python3 /srv/app/build.py", timeout_s=300)
    if built.exit_code:
        yield f"app/{file} cannot be loaded: {built.stderr[-3000:]}"
        return
    ws.write("loaded.json", built.stdout)
    report = ws.json("loaded.json")
    loaded, failed, bulk = report[file].values()
    written = len(re.findall(r"^\s*INSERT ", ws.read(f"app/{file}"), re.MULTILINE | re.IGNORECASE))
    lost = written - len(failed) - sum(report["records"].values())
    if bulk:
        yield (
            f"app/{file}: {bulk} statements write several records each. Write an INSERT for each record, so that a "
            "mistake costs one record and not a whole table"
        )
    elif file == "data.sql" and lost > 0:  # A trigger in schema.sql may hold an INSERT.
        why = (
            f"app/{file}: {lost} of {written} INSERTs are lost. They made no record, and are not among the "
            f"{len(failed)} statements that fail. Look for a quote that is not doubled, which swallows what follows, "
            "or a transaction that is not committed"
        )
        yield "\n".join([why, *failed[:MOST_SHOWN]])
    elif len(failed) > max_failed * (loaded + len(failed)):
        yield (
            f"app/{file}: {len(failed)} of {loaded + len(failed)} statements fail, and at most {max_failed:.0%} may:\n"
            + "\n".join(failed[:MOST_SHOWN])
        )
    elif not report["records"]:
        yield f"app/{file} makes no table"
    if file == "data.sql" and (empty := [table for table, records in report["records"].items() if not records]):
        yield f"app/{file} leaves these tables empty: {', '.join(empty)}"


@check
def fits_the_database(ws: Workspace):
    """The functions in interface.json have different names and use tables that exist."""
    tables = ws.json("loaded.json")["records"]
    names = [function["name"] for function in ws.json("interface.json")["functions"]]
    for name in sorted({name for name in names if names.count(name) > 1}):
        yield f"interface.json: {names.count(name)} functions are called {name}"
    for function in ws.json("interface.json")["functions"]:
        for table in function["tables"]:
            if table not in tables:
                yield f"interface.json: {function['name']} uses the table {table}; there are only {', '.join(tables)}"


@check
async def serves_its_interface(ws: Workspace):
    """The server starts and lists the functions of interface.json, with their arguments."""
    async with app_in_sandbox(ws) as sandbox:
        await sandbox.exec("python3 /srv/app/build.py", timeout_s=300)
        listed = await sandbox.exec("python3 /srv/app/tool.py list", timeout_s=60)
    if listed.exit_code:
        yield f"app/server.py does not start and list its tools. {listed.stdout[-3000:]}"
        return
    tools = [json.loads(line) for line in listed.stdout.splitlines()]
    served = {tool["name"]: set(tool["arguments"]["properties"]) for tool in tools}
    wanted = {function["name"]: set(function["arguments"]) for function in ws.json("interface.json")["functions"]}
    for name in sorted(wanted.keys() - served.keys()):
        yield f"app/server.py has no tool {name}, which is in interface.json"
    for name in sorted(served.keys() - wanted.keys()):
        yield f"app/server.py has a tool {name}, which is not in interface.json"
    for name in sorted(served.keys() & wanted.keys()):
        if served[name] != wanted[name]:
            yield (
                f"app/server.py: {name} takes the arguments {sorted(served[name])}, "
                f"but in interface.json it takes {sorted(wanted[name])}"
            )


@check
async def verifier_runs(ws: Workspace):
    """The verifier gives a verdict on the database as it was at the beginning, whichever that is."""
    async with app_in_sandbox(ws) as sandbox:
        await sandbox.exec("python3 /srv/app/build.py", timeout_s=300)
        ran = await sandbox.exec(
            "python3 /tests/grade.py /srv/app/initial.sqlite /srv/app/db.sqlite /work/answer.json", timeout_s=60
        )
    if ran.exit_code not in (0, 3):
        yield f"tests/verify.py fails when nobody has done anything yet and there is no answer: {ran.stderr[-3000:]}"


@check
async def scripts_run(ws: Workspace):
    """The solution and the near miss run to their end. Harbor grades what a script left, also when it broke off."""
    for script in ("solution/solve.sh", "near-miss.sh"):
        # Each has its own sandbox, as in Harbor, so the near miss cannot live on what the solution left.
        async with app_in_sandbox(ws) as sandbox:
            await sandbox.exec("python3 /srv/app/build.py", timeout_s=300)
            ran = await sandbox.exec("cat > /srv/script && bash /srv/script", stdin=ws.read(script), timeout_s=600)
        if ran.exit_code:
            printed = (ran.stdout + ran.stderr)[-3000:]
            yield f"{script} breaks off with the exit code {ran.exit_code}. The end of what it printed:\n{printed}"


@check(keeps="task/")
def packaged(ws: Workspace):
    """It judges nothing. It puts the Harbor task together in task/, for the checks after it to try out."""
    ws.copy(HERE / "task", "task")
    ws.copy("app", "task/environment/app")
    ws.copy("solution", "task/solution")
    ws.copy("tests/verify.py", "task/tests/verify.py")
    about = ws.json("about.json") | {"request": ws.read("request.md").strip()}
    for file in ("task/task.toml", "task/instruction.md"):
        text = ws.read(file)
        for name, value in about.items():
            text = text.replace(f"{{{name}}}", value)
        ws.write(file, text)
