"""Turn a real document and an occupation into a piece of office work, as a Harbor task that a rubric grades."""

import json
from asyncio import gather
from pathlib import Path

from checks import (
    GOLDEN,
    READER,
    REFERENCES,
    REQUEST,
    RUBRIC,
    every_file_opens,
    facts_tell_good_from_bad,
    nothing_is_given_away,
    request_reads_like_one,
    rubric_is_weighted,
    two_to_five_references,
)
from judges import DEFECTS, defects, no_gaps, purpose, quality

from minicomb import LLM, Agent, Reject, SettingsError, Workspace, json_matches, step, verify
from minicomb.harbor import noop_fails, oracle_passes, solve, valid

HERE = Path(__file__).parent
FITS = {
    "type": "object",
    "required": ["why", "fits"],
    "properties": {"why": {"type": "string"}, "fits": {"type": "boolean"}},
    "additionalProperties": False,
}


@step(writes=["task/", "report.json"])
async def office_work(
    ws: Workspace, grader: dict[str, str], rounds=10, votes=3, repairs=3, tries=3, oracle_tries=5, facts=1 / 3
) -> dict[str, object]:
    """`grader` is the model inside the finished task: its `model`, `url` and `key_env`. The defaults of `rounds`,
    `votes` and `oracle_tries` are the published ones."""
    seed = (await ws.json("item.json"))["seed"]
    if not await ws.exists(seed):
        raise SettingsError(f"{seed} is missing; run `uv run fetch.py` first")
    await lay_out(ws, seed, grader)
    await read_seed(ws)
    await judge_seed(ws)
    await describe(ws)

    findings: list[str] = []
    for _ in range(repairs + 1):
        await build(ws, seed, findings, rounds=rounds, facts=facts)
        filtered, findings = await independent_filter(ws, votes=votes)
        if findings:
            tester = "the independent filter"
            continue
        attacks, findings = await attack(ws)
        if not findings:
            break
        tester = "the attack"
    else:
        raise Reject(f"{tester} still finds faults after {repairs} repairs", problems=findings)
    solved = await try_out(ws, tries=tries, oracle_tries=oracle_tries)

    report = {"filter": filtered, "attacks": attacks, **solved}
    await ws.write_json("report.json", report)
    return {"deliverables": (await ws.json(RUBRIC))["deliverables"], "pass_rate": solved["pass_rate"]}


async def lay_out(ws: Workspace, seed: str, grader: dict[str, str]) -> None:
    """Put the parts of the task that are the same for all of them into `task/`, and the seed as it is."""
    await ws.copy(HERE / "template", "task")
    env = {
        "JUDGE": f"openai/{grader['model']}",  # LiteLLM's name: the kind of API, then the model
        "OPENAI_BASE_URL": grader["url"],
        "OPENAI_API_KEY": f"${{{grader['key_env']}}}",
    }
    lines = [f"{name} = {json.dumps(value)}" for name, value in env.items()]
    await ws.write("task/task.toml", "\n".join([await ws.read("task/task.toml"), "[verifier.env]", *lines, ""]))
    image = (HERE / "image" / "Dockerfile").read_text()
    reward_kit = "RUN pip install --no-cache-dir harbor-rewardkit==0.2.4"
    await ws.write("task/environment/Dockerfile", f"{image}COPY files/ /app/files/\nWORKDIR /app\n")
    await ws.write("task/tests/Dockerfile", f"{image}{reward_kit}\nCOPY . /tests/\n")
    await ws.copy(seed, REFERENCES + seed)


@step
async def read_seed(ws: Workspace) -> None:
    """The seed as text, for the models that get no sandbox."""
    read = await ws.run(f"python3 {READER} text {REFERENCES} text/references", writes="text/", timeout_s=600)
    if read.exit_code:
        raise Reject(f"the seed does not open or has no text: {read.stderr.strip()[-600:]}")


@step
async def judge_seed(ws: Workspace) -> str:
    answer = await LLM("seed_judge").ask(await _prompt("judge_seed.md", ws), schema=FITS)
    if not answer["fits"]:
        raise Reject(f"the document carries no task for this occupation: {answer['why']}")
    return answer["why"]


@step
async def describe(ws: Workspace) -> None:
    await ws.write("description.md", await LLM("writer").ask(await _prompt("describe.md", ws)))


async def _prompt(name: str, ws: Workspace) -> str:
    files = ["item.json", *await ws.files("text/references/")]
    shown = [f'<file name="{file}">\n{await ws.read(file)}\n</file>' for file in files]
    return "\n\n".join([(HERE / "prompts" / name).read_text(), *shown])


@step
async def build(ws: Workspace, seed: str, findings: list[str], *, rounds: int, facts: float) -> int:
    """The author makes the whole task folder in one episode, and the quality gate sends it back until it passes."""
    prompt = (HERE / "prompts" / "build.md").read_text()
    if findings:
        prompt = "\n\n".join([prompt, (HERE / "prompts" / "repair.md").read_text(), *findings])
    work = await Agent("author").work(
        ws,
        prompt,
        writes=[REQUEST, REFERENCES, f"!{REFERENCES}{seed}", GOLDEN, RUBRIC],
        attempts=rounds,
        until=[
            json_matches(RUBRIC, json.loads((HERE / "rubric.schema.json").read_text())),
            (two_to_five_references.bind(seed=seed), request_reads_like_one, rubric_is_weighted.bind(facts=facts)),
            every_file_opens,
            (facts_tell_good_from_bad, nothing_is_given_away),
            valid.at("task"),
            (oracle_passes.at("task"), noop_fails.at("task")),
            quality,
        ],
    )
    return work.attempts


@step
async def independent_filter(ws: Workspace, *, votes: int) -> tuple[dict[str, int], list[str]]:
    """Judges of another model family vote on each class of defects. One that most of them see is a finding."""
    report = await verify(ws, [(defects,) * votes])
    seen = {defect: sum(not (each.scores or {}).get(defect) for each in report.results) for defect in DEFECTS}
    return seen, [*report.problems] if any(2 * count > votes for count in seen.values()) else []


@step
async def attack(ws: Workspace) -> tuple[dict[str, dict[str, float]], list[str]]:
    """Two attackers hand something in. What the rubric and a judge of the purpose disagree on is a finding."""
    given, attacker = [REQUEST, REFERENCES, "text/references/"], Agent("attacker")
    white, black = ws.fork(), ws.fork()
    white_box, black_box = [(HERE / "prompts" / f"{name}_box.md").read_text() for name in ("white", "black")]
    await gather(
        attacker.work(white, white_box, sees=[*given, "task/tests/"], writes=["handed_in/", "how.md"]),
        attacker.work(black, black_box, sees=given, writes=["handed_in/", "unclear.md"]),
    )
    (by_white, about_white), (by_black, about_black), doubts = await gather(
        compare(white), compare(black), verify(black, [no_gaps])
    )
    if about_white:
        about_white.append(f"How the attacker who knows the rubric made this work:\n{await white.read('how.md')}")
    outcome = {"white_box": by_white, "black_box": {**by_black, "clear": doubts.passed}}
    return outcome, [*about_white, *about_black, *doubts.problems]


async def compare(attack: Workspace) -> tuple[dict[str, float], list[str]]:
    """Give the same files to the task's grader and to a judge who knows only the purpose of the request."""
    await attack.copy("handed_in", GOLDEN)
    trials = await solve(attack.at("task"), None, times=1, replacements=2)
    graded = next(trial for trial in trials.trials if trial.valid)
    grader = trials.logs.at(f"{graded.folder.name}/verifier")

    await attack.remove("handed_in/")
    if await grader.exists("submission/"):  # What the grader read. Files that do not open have none.
        await attack.copy("submission", "handed_in", of=grader)
    judged = await verify(attack, [purpose])

    # The rubric alone has to refuse the work, also where the grader's question about its integrity did it.
    rubric = await grader.json("details.json")
    # Work that is right in the main but lacks a part has 2 of 4 points, and the rubric may see it either way.
    points = (judged.results[0].scores or {}).get("purpose", 0)
    findings = []
    if rubric["meets_rubric"] and points < 2:
        findings.append(
            f"The rubric gives {rubric['score']:.0%} of the points to work that does not serve the purpose, so it is "
            "too weak. What is wrong with the work:\n" + "\n".join(judged.problems)
        )
    if not trials.passes and points > 2:
        findings.append(
            "The grader refuses work that serves the purpose, so the rubric asks for too much or for something that "
            f"nobody could know. What the grader said:\n{json.dumps(rubric, indent=1)}"
        )
    return {"score": rubric["score"], "reward": trials.passes, "purpose": points}, findings


@step
async def try_out(ws: Workspace, *, tries: int, oracle_tries: int) -> dict[str, float]:
    """The model answer passes every time, and a strong model at least once."""
    oracle, solver = await gather(
        solve(ws.at("task"), None, times=oracle_tries, replacements=2),
        solve(ws.at("task"), Agent("solver"), times=tries, replacements=2),
    )
    if oracle.passes < oracle.valid:
        raise Reject(f"the grader is unsteady: the model answer passes in {oracle.passes} of {oracle.valid} trials")
    if not solver.passes:
        raise Reject(f"a strong model solves it in none of {solver.valid} tries")
    return {"oracle_pass_rate": oracle.pass_rate, "pass_rate": solver.pass_rate}
