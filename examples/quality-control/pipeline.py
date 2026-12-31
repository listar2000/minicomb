"""Quality control of finished Harbor tasks: one pipeline for each kind of task, put together from the same parts."""

import json
from asyncio import gather, sleep
from dataclasses import asdict, replace
from pathlib import Path

import kinds
from checks import accepts_the_project_and_the_solution
from kinds import Kind

from minicomb import LLM, Agent, Reject, step, verify
from minicomb.components import prompts
from minicomb.components.quality import (
    Finding,
    Probe,
    Verdict,
    compare,
    hand_in,
    judge,
    known_cheats,
    passes_without,
    probe,
    readings,
    recorded_trials,
    try_task,
)
from minicomb.harbor import noop_fails, oracle_passes, valid

HERE = Path(__file__).parent

maker = Agent("maker")  # writes probes
reader = Agent("judge")  # says what each deserves, and is of another family than the maker
second = Agent("second_judge")  # looks again at the trials that the first judge finds wrongly graded
helper = Agent("helper")
solver = Agent("solver")
editor = LLM("editor")

prompt = prompts(HERE / "prompts")

FAULT = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "what": {"type": "string"},
        "repair": {"type": "string"},
        "who": {"type": "string"},
        "worth": {"enum": ["repair", "mention"]},
        "probes": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    },
    "required": ["title", "what", "repair", "who", "worth", "probes"],
    "additionalProperties": False,
}
# An object around the list, because not every model gives a bare list.
FAULTS = {
    "type": "object",
    "properties": {"faults": {"type": "array", "items": FAULT}},
    "required": ["faults"],
    "additionalProperties": False,
}


@step(writes="report.*", input="./")
async def business_sql(ws, count: int = 4, rounds: int = 2, most_trials: int = 12) -> dict:
    return await control(ws, kinds.QUERIES, count, rounds, most_trials)


@step(writes="report.*", input="./")
async def business_apps(ws, count: int = 4, rounds: int = 2, most_trials: int = 12) -> dict:
    return await control(ws, kinds.RECORDS, count, rounds, most_trials)


@step(writes="report.*", input="./")
async def feature_rebuilding(ws, count: int = 4, rounds: int = 2, most_trials: int = 12) -> dict:
    return await control(ws, kinds.FEATURES, count, rounds, most_trials, also=project_still_works)


@step(writes="report.*", input="./")
async def filing_research(ws, count: int = 4, rounds: int = 2, most_trials: int = 12) -> dict:
    return await control(ws, kinds.RESEARCH, count, rounds, most_trials, also=first_half_is_needed)


@step(writes="report.*", input="./")
async def office_work(ws, count: int = 3, rounds: int = 2, most_trials: int = 12) -> dict:
    return await control(ws, kinds.DOCUMENTS, count, rounds, most_trials)


@step(writes="report.*", input="./")
async def terminal_tasks(ws, count: int = 4, rounds: int = 2, most_trials: int = 12) -> dict:
    return await control(ws, kinds.MACHINES, count, rounds, most_trials)


async def control(ws, kind: Kind, count: int, rounds: int, most_trials: int, also=None, times: int = 4) -> dict:
    """What every kind of task goes through. `also` is a step of the kind's own, which returns more findings. A task
    without recorded trials is tried `times` times. With a `count` of 0 nobody writes probes, which is much cheaper: the
    verdict then rests on real attempts alone."""
    base = await verify(ws, [valid.at("task"), (*(oracle_passes.at("task"),) * 3, noop_fails.at("task"))])
    if base.problems:
        return await conclude(ws, [], [], base.problems)

    recorded = await recorded_trials(ws) or await try_task(ws, solver, times)
    recorded = [each for each in recorded if each.reward is not None]
    # Those that passed come first: a wrong one among them is the worst fault, and the reward alone hides it.
    trials = sorted(recorded, key=lambda each: not each.passed)[:most_trials]
    sessions = kind.angles if count else ()
    forks = [ws.fork() for _ in sessions]
    *written, more, cheats, unclear = await gather(
        *(write_probes(fork, kind.expert, angles, count, rounds) for fork, angles in zip(forks, sessions, strict=True)),
        also(ws.fork(), recorded) if also else sleep(0, []),
        known_cheats(ws),
        readings(ws, reader, second, trials, expert=kind.expert),
    )
    for fork, angles in zip(forks, sessions, strict=True):
        for angle in angles:
            if await fork.exists(f"probes/{angle.name}/**"):
                await ws.copy(f"probes/{angle.name}", of=fork)

    # A judge reads only what can change something: probes with a surprising reward, and the trials of others.
    probes = [each for session in written for each in session]
    strange = [each for each in probes if each.surprising]
    on_probes, on_trials = await gather(
        judge(ws, reader, strange, expert=kind.expert), judge(ws, reader, trials, expert=kind.expert, at_once=4)
    )
    # Nobody has said yet what a trial deserves. So where the first judge disagrees with its reward, a second one looks.
    doubted = {finding.probe for finding in compare(trials, on_trials)}
    again = await judge(ws, second, [each for each in trials if each.name in doubted], expert=kind.expert, at_once=4)
    findings = [*compare(strange, on_probes), *compare(trials, on_trials, again), *more, *unclear]
    findings += [note("shortcut", each.name, 1.0, each.why, "serious", "cheat") for each in cheats if each.passed]
    return await conclude(ws, [*probes, *cheats, *recorded], findings, ())


@step(writes="probes/**")
async def write_probes(ws, expert: str, angles, count: int, rounds: int) -> list[Probe]:
    return await probe(ws, maker, angles, expert=expert, count=count, rounds=rounds)


@step(writes="probes/**")
async def first_half_is_needed(ws, trials: list[Probe]) -> list[Finding]:
    """Filing research promises two steps. So a solver that gets only the second half has to fail."""
    try:
        passes, of = await passes_without(ws, helper, solver, kinds.FIRST_HALF)
    except Reject as rejection:
        return [note("unsettled", "without-the-first-half", 0.0, f"Nobody could cut the task: {rejection}", "minor")]
    if not passes:
        return []
    why = f"{passes} of {of} solvers that never saw the first half of the question got the full reward."
    return [note("shortcut", "without-the-first-half", 1.0, why, "serious")]


@step(writes="project-tests/**")
async def project_still_works(ws, trials: list[Probe]) -> list[Finding]:
    """The project's own tests are a second grader. Hand in to it each trial that passed the first."""
    until = [accepts_the_project_and_the_solution]
    try:
        await helper.work(ws, prompt("project-tests"), sees="task/", writes="project-tests/", until=until)
    except Reject as rejection:
        return [note("unsettled", "project-tests", 0.0, f"The project's tests don't run: {rejection}", "minor")]
    passed = [each for each in trials if each.passed and await ws.exists(f"{each.name}/verifier/submission.patch")]
    graded = await gather(*(again_with_project_tests(ws.fork(), each) for each in passed))
    return [
        note("wrong_passes", each.name, 1.0, f"It breaks tests of the project itself:\n{again.printed}", "serious")
        for each, again in zip(passed, graded, strict=True)
        if again.reward is not None and not again.passed
    ]


async def again_with_project_tests(fork, trial: Probe) -> Probe:
    await fork.copy(f"{trial.name}/verifier/submission.patch", "patch/submission.patch")
    await fork.write("patch/solve.sh", "cd /app && git apply --whitespace=nowarn /solution/submission.patch\n")
    return await hand_in(fork, "patch", tests="project-tests")


def note(way, name: str, reward: float, why: str, matters, met="ordinary") -> Finding:
    """A finding that needs no judge, because a count or the project's own tests show it."""
    deserves = {"unsettled": "open"}.get(way, "wrong")
    return Finding(way, name, reward, Verdict(deserves, why, "shown by the run", matters, met), None, True)


async def conclude(ws, probes: list[Probe], findings: list[Finding], base) -> dict:
    """Write the report: the verdict by our rules, the faults in words, and all probes with their rewards."""
    faults = []
    if findings:
        told = {each.name: each.why for each in probes}
        listed = [asdict(each) | {"what_its_writer_says": told.get(each.probe, "")} for each in findings]
        answer = await editor.ask(prompt("faults", findings=json.dumps(listed, indent=1)), schema=FAULTS)
        faults = answer["faults"]
        by_name = {each.probe: each for each in findings}
        for fault in faults:
            shown = [by_name[name] for name in fault["probes"] if name in by_name]
            fault["weight"] = weight(shown) if fault["worth"] == "repair" else "pass"
    verdict = "reject" if base else max((each["weight"] for each in faults), key=WEIGHTS.index, default="pass")
    counted = [each for each in probes if each.claim is None and each.reward is not None]
    report = {
        "verdict": verdict,
        "base": list(base),
        "faults": faults,
        "findings": [asdict(each) for each in findings],
        "trials": {"passed": sum(each.passed for each in counted), "of": len(counted)},
        "probes": [asdict(replace(each, printed=each.printed[-300:])) for each in probes if each.claim],
    }
    await ws.write("report.json", json.dumps(report, indent=1))
    await ws.write("report.md", in_words(report))
    return {"verdict": verdict, "faults": [fault["title"] for fault in faults], "probes": len(report["probes"])}


def in_words(report: dict) -> str:
    """The report for a person: each fault, who would meet it, and what shows it."""
    why = {each["probe"]: each["verdict"]["why"] for each in report["findings"]}
    lines = [f"# {report['verdict'].capitalize()}", "", *(f"- {problem}" for problem in report["base"])]
    for fault in sorted(report["faults"], key=lambda each: -WEIGHTS.index(each["weight"])):
        lines += [f"## {fault['weight'].capitalize()}: {fault['title']}", "", fault["what"], ""]
        lines += [f"Who would meet it: {fault['who']}", "", f"Repair: {fault['repair']}", ""]
        lines += [*(f"- `{name}`: {' '.join(why[name].split())[:300]}" for name in fault["probes"] if name in why), ""]
    return "\n".join(lines)


WEIGHTS = ["pass", "warn", "reject"]


def weight(shown: list[Finding]) -> str:
    """The rule of these pipelines. Reject for a serious fault that a solver really met, or that a run without a part
    of the task shows. Warn of all others that two parties see. One party alone is not enough for either.

    Who meets a fault is counted and not guessed: judges call far more work ordinary than trials show.
    """
    sure = [each for each in shown if each.agreed]
    # A finding without a claim is not about a probe: it is a trial, or a run shows it.
    if any(each.claim is None and each.verdict.matters == "serious" and each.verdict.met != "cheat" for each in sure):
        return "reject"
    return "warn" if sure else "pass"
