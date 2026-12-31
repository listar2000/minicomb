"""Turn one accepted source package into one AWS Harbor task, hardened in rounds against a solver.

An item is a folder that holds `package/`, with the research on one real failure. A task is delivered however its rounds
end, and `record.json` says how: `accepted`, or one of three `failed_*`.
"""

import asyncio
import hashlib
import tomllib
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from brief import missing_fields, prompt, render_brief
from checks import (
    EMULATORS,
    Decision,
    Policy,
    blamed,
    decide,
    gate,
    history,
    judges_every_failure,
    revision_gives_nothing_away,
    revision_passes_gate,
)
from evidence import file_trial

from minicomb import Agent, MinicombError, Reject, Version, Workspace, step, verify
from minicomb.harbor import solve

author = Agent("author")
steward = Agent("steward")
solver = Agent("solver")

PACKAGE = ["package/README.md", "package/report.json", "package/materials.json", "package/data/", "package/record.json"]
WORK = ["task/", "notes/", "workbench/**"]
"""What the author makes and the steward revises. The checks say which files have to be in it."""


@step(input="./", writes=["task/", "notes/", "history/", "record.json"])
async def issue_fixing(
    ws: Workspace,
    solver_model: str,
    solver_agent: str,
    solver_effort: str,
    solver_timeout_s: int,
    emulator: str = "floci",
    max_rounds: int = 4,
    trials: int = 3,
    pass_ceiling: int = 2,
    replacements: int = 3,
) -> dict:
    policy = Policy(
        emulator=emulator,
        max_rounds=max_rounds,
        trials=trials,
        pass_ceiling=pass_ceiling,
        replacements=replacements,
        solver_model=solver_model,
        solver_agent=solver_agent,
        solver_effort=solver_effort,
        solver_timeout_s=solver_timeout_s,
    )
    await prepare(ws, policy)
    await author.work(ws, prompt("author").removesuffix("\n"), writes=WORK, until=gate(policy))
    decision, rounds = await harden(ws, policy)
    return await deliver(ws, decision, rounds, policy)


@step
async def prepare(ws: Workspace, policy: Policy) -> None:
    """Check the package before any money is spent on it, and put beside it what the author reads."""
    if missing := [name for name in PACKAGE if not await ws.exists(name)]:
        raise Reject(f"the source package has no {', '.join(missing)}")
    if (await ws.json("package/record.json")).get("accepted") is not True:
        raise Reject(
            "package/record.json: this source package was not accepted by its judge; only accepted packages become "
            "tasks"
        )
    report = await ws.json("package/report.json")
    if missing := missing_fields(report):
        raise Reject(f"package/report.json is missing field(s) that the pipeline needs: {', '.join(missing)}")
    await ws.write("brief.md", render_brief(report, policy))
    await ws.copy(Path(__file__).parent / "knowledge")
    emulator = EMULATORS / policy.emulator
    await ws.copy(emulator / "environment.md")
    if (emulator / "venue").is_dir():
        await ws.copy(emulator / "venue")


@step
async def harden(ws: Workspace, policy: Policy) -> tuple[Decision, int]:
    """Probe, judge and revise until a round ends the task. Return how it ended, and after how many rounds."""
    for number in range(1, policy.max_rounds + 1):
        probed = await probe(ws, number, policy)
        verdict, refused = await sit(ws, probed, policy) if probed["valid"] == policy.trials else (None, "")
        decision = decide(probed, verdict, policy, refused)
        if decision.stop:
            await ws.copy(f"{history(number)}/task", "task")  # What was probed is what ships.
            return decision, number
    raise AssertionError("the last round always ends the task")


# A round


@step
async def probe(ws: Workspace, number: int, policy: Policy) -> dict:
    """Run the solver on the task as it is until `trials` valid trials are in, or no replacement remains."""
    folder = history(number)
    await ws.copy("task", f"{folder}/task")
    await ws.copy("notes/journal.md", f"{folder}/journal.md")
    task_sha256 = checksum(await ws.at("task").hashes())
    rows: list[dict] = []
    # `solve` replaces a trial without a reward. This loop also replaces one whose reward says nothing.
    while need := policy.trials - sum(row["valid"] for row in rows):
        spare = policy.trials + policy.replacements - len(rows) - need
        if spare < 0:
            break
        ran = await solve(ws.at("task"), solver, times=need, replacements=spare, allow_fewer=True)
        errors = [trial.error for trial in ran.trials]
        rows += await file_trials(ws, ran.logs, folder, len(rows) + 1, errors, policy.solver_model, task_sha256)

    invalid = [row for row in rows if not row["valid"]]
    if need and all(row["provider_failure"] for row in invalid):
        # The item fails, and running it again repeats the round.
        raise MinicombError(
            f"round {number} filled {policy.trials - need} of {policy.trials} trials: the solver's provider kept "
            f"failing ({invalid[-1]['provider_failure']}). Run the item again once it recovers."
        )
    probed = {
        "round": number,
        "task_sha256": task_sha256,
        "valid": policy.trials - need,
        "passes": sum(row["valid"] and (row["reward"] or 0) >= 1 for row in rows),
        "reruns": max(0, len(rows) - policy.trials),
        "trials": rows,
    }
    await ws.write_json(f"{folder}/probe.json", probed)
    return probed


@step
async def file_trials(
    ws: Workspace, logs: Version, folder: str, first: int, errors: list[str | None], model: str, task_sha256: str
) -> list[dict]:
    """Keep the evidence of the trials, which ended with these `errors`, as `trial-<first>` and on.

    A step of its own because it packs archives, whose bytes differ each time: a rerun has to reuse them.
    """
    rows, local = [], await logs.fetch()
    for index, error in enumerate(errors):
        kept = local / f"kept/trial-{first + index}"
        source = local / f"trial-{index + 1}"
        rows.append(await asyncio.to_thread(file_trial, source, kept, model, task_sha256, error))
        await ws.copy(kept, f"{folder}/{kept.name}")
    return rows


@step(writes=[*WORK, "history/"])
async def sit(ws: Workspace, probed: dict, policy: Policy) -> tuple[dict | None, str]:
    """One sitting of the steward. Return its verdict, and why its revision was refused if it was.

    A sitting that was refused still gives its verdict if that part was sound, and hands back its notes and workbench.
    """
    number, refused = probed["round"], ""
    left = policy.max_rounds - number
    message = prompt(
        "steward",
        round=number,
        max_probes=policy.max_rounds,
        trials=policy.trials,
        ceiling=policy.pass_ceiling,
        passes=probed["passes"],
        solver=policy.solver_model,
        last=f"{left} round(s) remain after this one."
        if left
        else "This is the last round: judge it; no revision will be probed.",
    ).removesuffix("\n")
    judged = judges_every_failure.bind(probe=probed)
    revised = revision_passes_gate.bind(probe=probed, policy=policy)
    worded = revision_gives_nothing_away.bind(probe=probed, policy=policy)
    try:
        await steward.work(ws, message, writes=["verdict.json", *WORK], until=[judged, (revised, worded)])
    except Reject as rejection:
        refused, end = " | ".join(rejection.problems)[:600], rejection.version
        if end is None or not (await verify(end.fork(), [judged])).passed:
            return None, refused
        for name in ("verdict.json", "notes", "workbench"):
            if await end.exists(name):
                await ws.copy(name, of=end)
    await ws.copy("verdict.json", f"{history(number)}/verdict.json")
    return await ws.json("verdict.json"), refused


# The delivery


@step
async def deliver(ws: Workspace, decision: Decision, rounds: int, policy: Policy) -> dict:
    """A step of its own because of its timestamp: a rerun reuses the record as it was."""
    report, config = await ws.json("package/report.json"), tomllib.loads(await ws.read("task/task.toml"))
    hashes = await ws.at("task").hashes()
    record = {
        "schema_version": "issue-fixing-record-v1",
        "source_slug": report["seed_id"],
        "source": {name: report["source"][name] for name in ("title", "canonical_url")},
        "task_slug": config["task"]["name"],
        "task_type": config["metadata"]["task_type"],
        "status": decision.status,
        "reason": decision.reason,
        "rounds": [await round_row(ws.at(history(number))) for number in range(1, rounds + 1)],
        "policy": asdict(policy),
        "task_checksum": checksum(hashes),
        "hashes": hashes,
        "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    await ws.write_json("record.json", record)
    return {"task_slug": record["task_slug"], "status": decision.status, "rounds": rounds}


async def round_row(folder: Workspace) -> dict:
    """One round for the record: its counts and rewards, and what the verdict said, when there is one."""
    probed = await folder.json("probe.json")
    verdict = await folder.json("verdict.json") if await folder.exists("verdict.json") else None
    failures = verdict["failures"] if verdict else []
    return {
        **{name: probed[name] for name in ("round", "task_sha256", "valid", "passes", "reruns")},
        "rewards": [row["reward"] for row in probed["trials"] if row["valid"]],
        "task_faults": len(blamed(verdict)) if verdict else None,
        "work_failures": sum(row["attribution"] == "work" for row in failures) if verdict else None,
        "verdict": verdict and verdict["summary"],
    }


def checksum(hashes: dict[str, str]) -> str:
    """One hash for a whole task, from the hash of each file."""
    return hashlib.sha256("".join(f"{name}\0{hashes[name]}\n" for name in sorted(hashes)).encode()).hexdigest()
