"""What code can decide about an app and its tasks. Whatever an agent wrote runs in a sandbox."""

import json
import re
from pathlib import Path

from minicomb import Workspace, check

HERE = Path(__file__).parent
MOST_SHOWN = 20


@check(writes="loaded.json")
def loads(ws: Workspace, file: str, max_failed: float):
    """At most a share of `max_failed` of the statements in app/`file` fail. No other record is lost, no table empty."""
    built = ws.run("python3 app/build.py", timeout_s=300)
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
def serves_its_interface(ws: Workspace):
    """The server starts and lists the functions of interface.json, with their arguments."""
    listed = ws.run("python3 app/build.py > /dev/null && python3 app/tool.py list", timeout_s=360)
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


@check(sees=["app/", "tests/"])
def verifier_runs(ws: Workspace):
    """The verifier gives a verdict on the database as it was at the beginning, whichever that is."""
    ask = "python3 tests/grade.py app/initial.sqlite app/db.sqlite /work/answer.json"
    ran = ws.run(f"python3 app/build.py > /dev/null && {ask}", timeout_s=360)
    if ran.exit_code not in (0, 3):
        yield f"tests/verify.py fails when nobody has done anything yet and there is no answer: {ran.stderr[-3000:]}"


@check(sees=["app/", "solution/", "near-miss.sh"])
def scripts_run(ws: Workspace):
    """The solution and the near miss run to their end. Harbor grades what a script left, also when it broke off."""
    for script in ("solution/solve.sh", "near-miss.sh"):
        # Each starts with a fresh app, as in Harbor, so the near miss cannot live on what the solution left.
        ran = ws.run(f"reload > /dev/null && bash {script}", timeout_s=900)
        if ran.exit_code:
            printed = (ran.stdout + ran.stderr)[-3000:]
            yield f"{script} breaks off with the exit code {ran.exit_code}. The end of what it printed:\n{printed}"


@check(writes="task/")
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
