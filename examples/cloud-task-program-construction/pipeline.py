"""Turn one real program, pinned to a commit, into a Harbor task that asks to rebuild it from how it behaves.

An agent first makes the program build and run beside an AWS emulator. A second one writes the task around it: what to
build, a guide, and tests whose expectations it observed on the real program. An item is a folder with `seed.json` and
`seed.md`. It ends with `export/`: the task and a record, or only the record if the program cannot run in this venue.
"""

import ast
import asyncio
import json
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

from qualification import qualified
from reference import plan_is_sound, ready, recipes_parse, reference_runs
from runtime.tools.acquisition import publish
from task import PIPELINE, RUNTIME, scaffold, task_name

from minicomb import Agent, Reject, Rubric, Workspace, check, step, verify
from minicomb.harbor import valid

HERE = Path(__file__).parent

preparer, curator = Agent("preparer"), Agent("curator")


@step(input="./", writes="export/")
async def program_construction(ws: Workspace) -> dict:
    await acquire(ws)
    await preparer.work(
        ws,
        _prompt("prepare"),
        writes=[
            "preparation.json",
            "preparation/dependencies.sh",
            "preparation/build.sh",
            "preparation/runtime.sh",
            "preparation/probe.sh",
            "public-docs/",
            "public-docs/interface.md",  # This guide has to be there. There may be others.
            "legal/**",
        ],
        until=[plan_is_sound, recipes_parse, reference_runs, ready],
    )
    plan = await ws.json("preparation.json")
    if plan["decision"] == "unsupported":
        await ws.write_json("export/record.json", {"status": "unsupported_reference", "preparation": plan})
        return {"status": "unsupported_reference", "reason": plan["reason"]}

    await start_task(ws)
    handoff = plan.get("handoff") or json.dumps(plan, indent=2)
    work = await curator.work(
        ws,
        f"{_prompt('author')}\nPreparation handoff:\n{handoff}",
        writes=[
            "task/instruction.md",
            "task/tests/",
            "public-docs/",
            "public-docs/interface.md",
            "curation.md",
            "legal/**",
            "experiments/**",
            "previews/**",
        ],
        until=[tests_parse.at("task/tests"), task_completed, valid.at("task"), reviewed, qualified],
    )
    await export(ws, work.attempts)
    tests = (await ws.json("evidence.json"))["rows"][0]["tests"]
    return {"status": "valid", "attempts": work.attempts, "tests": len(tests)}


def _prompt(name: str) -> str:
    return (HERE / "prompts" / f"{name}.md").read_text()


@step
async def acquire(ws: Workspace) -> None:
    """Check the pinned archives, and keep where they came from, their manuals and licences. The source stays out: the
    build and the agents fetch it again with `tools/source_workspace.py`."""
    seed = await ws.json("seed.json")
    if not (isinstance(seed, dict) and seed.get("repository") and seed.get("commit")):
        raise Reject("seed.json needs a repository and a commit")
    with tempfile.TemporaryDirectory() as folder:
        await asyncio.to_thread(publish, seed, Path(folder), user_agent=f"{PIPELINE}/1")
        for name in ("provenance.json", "upstream-docs", "legal"):
            await ws.copy(Path(folder, name))
    for name in ("acquisition.py", "source_workspace.py"):
        await ws.copy(RUNTIME / "tools" / name, f"tools/{name}")
    await ws.copy(HERE / "prompts/fixtures.md", "guidance/fixtures.md")


# The task


@step
async def start_task(ws: Workspace) -> None:
    for name in ("tools/preview.py", "tools/preview_report.py", "task/runtime_adapter.py"):
        await ws.copy(RUNTIME / name, f"tools/{Path(name).name}")
    await scaffold(ws)


@check
async def tests_parse(ws: Workspace) -> AsyncIterator[str]:
    """Works on `task/tests`."""
    if not await ws.exists("**/test_*.py"):
        yield "Write test_*.py modules for the admitted behavior"
    for name in await ws.files("**/*.py"):
        try:
            ast.parse(await ws.read(name))
        except (SyntaxError, ValueError) as error:
            yield f"{name}: the verifier cannot run: {error}"


@check(writes=["task/", "legal/**"])
async def task_completed(ws: Workspace) -> None:
    """Finds nothing. It adds what the curator may not decide, so that one task is reviewed, tried and exported."""
    await scaffold(ws)


# Without these two rules, a strict judge refused tasks for files that the author cannot change, and found new gaps in each
# review, so that no task was ever finished.
REVIEW_LIMITS = """
## What the author cannot change

The author writes `task/instruction.md`, `public-docs/` (copied to `task/environment/docs/`), `curation.md`, `experiments/`
and its own tests and helpers in `task/tests/`. The pipeline writes everything else and puts it back after each reply:
`task/task.toml`, `task/ATTRIBUTION.md`, `task/solution/`, all of `task/environment/` but `docs/`, and in `task/tests/` the
files `Dockerfile`, `docker-compose.yaml`, `runtime-dependencies.sh`, `floci_venue.py`, `engines/`, `harness.py`, `verify.py`,
`build.py`, `runtime_adapter.py`, `fixture_io.py`, `toolchains.py` and `test.sh`. So no criterion may fail because of these
files, and none may ask for a way around them, such as another Dockerfile. Packages that they install in the solver's
image may keep their own licence files there: what must stay out of it are notices of the reference program.

## When the reviews end

`number` in review.json says how many reviews there were before this one. After two, a criterion fails only for a
finding in review.json that is still not repaired, or for a defect that a repair brought in. Put anything else that you
find into `why`, as a note.
"""

CRITERIA = {
    "native_fidelity": (
        "Assertions reproduce pinned native behavior in the declared venue, supported by actual native shell experiments; source guides investigation. "
        "Reject a concrete contrary observation, not an awkward upstream behavior."
    ),
    "scope_adequacy": (
        "The suite exercises defining admitted capabilities and material interactions. Identify a concrete omitted mechanism or materially incomplete program "
        "that would still pass, not optional scope expansion. Scope reductions must retain a useful coherent application."
    ),
    "assertion_strength": (
        "Assertions discriminate wrong outcomes through independently inspected effects, complete relevant results and preserved state. Inspect native "
        "experiment outputs and test helpers. Check both wrong results accepted and equivalent permitted results rejected, including numeric value, "
        "boolean distinction and unordered collection multiplicity. Name a concrete counterexample against the public policy."
    ),
    "discoverability_and_packaging": (
        "The neutral brief, /docs/interface.md and callable reference make every graded obligation discoverable. Build and paths match the runtime. "
        "Licenses, notices and provenance belong only in the distribution's ATTRIBUTION.md, outside solver access. "
        "Guides establish invocation, scope and comparison rules while leaving meaningful native behavior to discover through reference experiments. "
        "No hidden-case answers, implementation recipes, complete behavioral answer sheets or gratuitous identity disclosure in the brief and guides."
    ),
}

review = Rubric(
    Agent("judge"),
    CRITERIA,
    name="task_review",
    instruction=_prompt("review") + REVIEW_LIMITS,
)


@check(writes="review.json")
async def reviewed(ws: Workspace) -> tuple[str, ...]:
    """Keeps the verdict, because the next review starts from the last one."""
    earlier = (await ws.json("review.json"))["number"] if await ws.exists("review.json") else 0
    report = await verify(ws, [review])
    await ws.write_json("review.json", {"number": earlier + 1, **report.as_json()})
    return report.problems


@step
async def export(ws: Workspace, attempts: int) -> None:
    seed = await ws.json("seed.json")
    await ws.copy("task", "export/task")
    record = {
        "status": "valid",
        "task_name": f"{PIPELINE}/{task_name(seed)}",
        "difficulty": "unmeasured",
        "upstream": f"{seed['repository']}@{seed['commit']}",
        "attempts": attempts,
        "input_digest": (await ws.json("evidence.json"))["input_digest"],
    }
    await ws.write_json("export/record.json", record)
