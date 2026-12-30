"""Turn one accepted source package into one AWS Harbor task, hardened in rounds against a solver.

An item is a folder that holds `package/`, with the research on one real failure. A task is delivered however its rounds
end, and `record.json` says how: `accepted`, or one of three `failed_*`.
"""

import tomllib
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

from brief import missing_fields, prompt, render_brief
from checks import (
    EMULATORS,
    Decision,
    Policy,
    blamed,
    checksum,
    decide,
    delivery,
    gate,
    judges_every_failure,
    revision_gives_nothing_away,
    revision_passes_gate,
)
from evidence import file_trial

from minicomb import Agent, MinicombError, Reject, Workspace, step, verify
from minicomb.harbor import solve

HERE = Path(__file__).parent

author = Agent("author")
steward = Agent("steward")
solver = Agent("solver")

PACKAGE = ["package/README.md", "package/report.json", "package/materials.json", "package/data/", "package/record.json"]
BRIEFED = [
    "brief.md",
    "environment.md",
    "knowledge/authoring.md",
    "knowledge/fair-difficulty.md",
    "knowledge/field-notes.md",
]
TASK = [
    "task/task.toml",
    "task/instruction.md",
    "task/environment/Dockerfile",
    "task/solution/solve.sh",
    "task/tests/test.sh",
]
NOTES = ["notes/DIFFICULTY.md", "notes/journal.md", "notes/shortcut/solve.sh"]


@step(needs=PACKAGE, makes=["task/", "notes/", "history/", "record.json"])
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
    await author.work(ws, prompt("author"), makes=[*TASK, *NOTES], until=gate(policy))
    decision, rounds = await harden(ws, policy)
    await deliver(ws, decision, rounds, policy)
    (await verify(ws, delivery())).require()
    return {"task_slug": ws.json("record.json")["task_slug"], "status": decision.status, "rounds": rounds}


@step(needs=PACKAGE, makes=BRIEFED)
async def prepare(ws: Workspace, policy: Policy) -> None:
    if ws.json("package/record.json").get("accepted") is not True:
        raise Reject(
            "package/record.json: this source package was not accepted by its judge; only accepted packages become "
            "tasks"
        )
    report = ws.json("package/report.json")
    if missing := missing_fields(report):
        raise Reject(f"package/report.json is missing field(s) the brief renders: {', '.join(missing)}")
    ws.copy(EMULATORS / policy.emulator / "environment.md", "environment.md")
    if (venue := EMULATORS / policy.emulator / "venue").is_dir():
        ws.copy(venue, "venue")
    ws.copy(HERE / "knowledge", "knowledge")
    ws.write("brief.md", render_brief(report, policy))


@step(needs=[*TASK, *NOTES], makes="history/decision.json")
async def harden(ws: Workspace, policy: Policy) -> tuple[Decision, int]:
    """Probe, judge and revise until a round ends the task. Return how it ended, and after how many rounds."""
    for number in range(1, policy.max_rounds + 1):
        probed = await probe(ws, number, policy)
        verdict, refused = None, ""
        if probed["valid"] == policy.trials:
            verdict, refused = await sit(ws, number, probed, policy)
        # A revision that was refused ends the task as the last round would, on the bytes that were probed.
        decision = decide(probed, verdict, policy.max_rounds if refused else number, policy)
        if refused:
            reason = (
                f"{decision.reason}; the revision answering round {number} never passed its gate, so the probed bytes "
                f"stand: {refused}"
            )
            decision = replace(decision, reason=reason)
        if decision.stop:
            ws.write_json("history/decision.json", {**asdict(decision), "rounds": number})
            return decision, number
    raise AssertionError("the last round always ends the task")


# A round


@step(needs=TASK, makes="history/")
async def probe(ws: Workspace, number: int, policy: Policy) -> dict:
    """Run the solver on a snapshot of the task until `trials` valid trials are in, or no replacement remains."""
    folder = f"history/round-{number}"
    ws.copy("task", f"{folder}/task")
    ws.copy("notes/journal.md", f"{folder}/journal.md")
    task_sha256 = checksum(ws.at("task").hashes())
    rows: list[dict] = []
    reruns = 0
    while need := policy.trials - sum(row["valid"] for row in rows):
        if rows:
            if reruns + need > policy.replacements:
                break
            reruns += need
        ran = await solve(ws.at(f"{folder}/task"), solver, times=need, allow_fewer=True)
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
        "reruns": reruns,
        "trials": rows,
    }
    ws.write_json(f"{folder}/probe.json", probed)
    return probed


@step
async def file_trials(
    ws: Workspace, logs: Workspace, folder: str, first: int, errors: list[str | None], model: str, task_sha256: str
) -> list[dict]:
    """Keep the evidence of the trials, which ended with these `errors`, as `trial-<first>` and on.

    A step of its own because it packs archives, whose bytes differ each time: a rerun has to reuse them.
    """
    return [
        file_trial(
            logs.at(f"trial-{index + 1}"),
            ws.at(f"{folder}/trial-{first + index}"),
            f"trial-{first + index}",
            model,
            task_sha256,
            error,
        )
        for index, error in enumerate(errors)
    ]


@step(needs="history/")
async def sit(ws: Workspace, number: int, probed: dict, policy: Policy) -> tuple[dict | None, str]:
    """One sitting of the steward. Return its verdict, and why its revision was refused if it was.

    A sitting that was refused still gives its verdict if that part was sound, and hands back its notes and workbench.
    """
    folder = f"history/round-{number}"
    before = ws.fork()
    judged = judges_every_failure.bind(probe=probed, journal_before=ws.read("notes/journal.md"))
    revised = revision_passes_gate.bind(probe=probed, number=number, policy=policy)
    worded = revision_gives_nothing_away.bind(probe=probed, number=number, policy=policy)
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
    )
    try:
        await steward.work(ws, message, makes=["verdict.json", *TASK, *NOTES], until=[judged, (revised, worded)])
    except Reject as rejection:
        refused, work = " | ".join(rejection.problems)[:600], rejection.workspace
        if work is None or not (await verify(work, [judged])).passed:
            return None, refused
        ws.adopt(work, "notes/", "workbench/")
        return work.json("verdict.json"), refused
    verdict = ws.json("verdict.json")
    ws.remove("verdict.json")
    ws.adopt(before, "history/")  # Only the pipeline writes there.
    if decide(probed, verdict, number, policy).stop:
        ws.copy(f"{folder}/task", "task")  # What was probed is what ships.
    ws.write_json(f"{folder}/verdict.json", verdict)
    return verdict, ""


# The delivery


@step(makes="record.json")
async def deliver(ws: Workspace, decision: Decision, rounds: int, policy: Policy) -> None:
    """A step of its own because of its timestamp: a rerun reuses the record as it was."""
    report, config = ws.json("package/report.json"), tomllib.loads(ws.read("task/task.toml"))
    hashes = ws.at("task").hashes()
    record = {
        "schema_version": "issue-fixing-record-v1",
        "source_slug": report["seed_id"],
        "source": {name: report["source"][name] for name in ("title", "canonical_url")},
        "task_slug": config["task"]["name"],
        "task_type": config["metadata"]["task_type"],
        "status": decision.status,
        "reason": decision.reason,
        "rounds": [round_row(ws.at(f"history/round-{number}")) for number in range(1, rounds + 1)],
        "policy": asdict(policy),
        "task_checksum": checksum(hashes),
        "hashes": hashes,
        "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    ws.write_json("record.json", record)


def round_row(folder: Workspace) -> dict:
    """One round for the record: its counts and rewards, and what the verdict said, when there is one."""
    probed = folder.json("probe.json")
    verdict = folder.json("verdict.json") if folder.exists("verdict.json") else None
    failures = verdict["failures"] if verdict else []
    return {
        **{name: probed[name] for name in ("round", "task_sha256", "valid", "passes", "reruns")},
        "rewards": [row["reward"] for row in probed["trials"] if row["valid"]],
        "task_faults": len(blamed(verdict)) if verdict else None,
        "work_failures": sum(row["attribution"] == "work" for row in failures) if verdict else None,
        "verdict": verdict and verdict["summary"],
    }
