"""Turn a thread from Server Fault into a terminal task, in the variant that a solver finds hardest."""

import json
from pathlib import Path
from urllib.parse import urlsplit

from checks import (
    choose,
    has_five_to_ten_tests,
    in_the_top_two_tiers,
    is_a_good_task,
    is_one_task,
    is_plain_text,
    is_rewritten,
    judge,
    remarks,
    unfit,
)

from minicomb import Agent, Reject, Work, Workspace, step, unchanged, verify
from minicomb.harbor import noop_fails, oracle_passes, solve, valid

HERE = Path(__file__).parent
VARIANTS = (1, 2, 3)  # from the most hints to the fewest
POSTS = ["thread.json", "seed.md"]  # what other people wrote, so no author may change it
READY = ["task/task.toml", "task/tests/test.sh", "task/SOURCE.md"]  # the files of a task that code writes
VERDICTS = ["flaw_in_task", "flaw_in_wording", "hard"]  # why a variant failed, as prompts/failures.md explains them
VERDICT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["why", "verdict"],
    "properties": {"why": {"type": "string"}, "verdict": {"type": "string", "enum": VERDICTS}},
}

author = Agent("author")
solver = Agent("solver")
investigator = Agent("investigator")


@step(needs="thread.json", makes=["task/", "variants/", "difficulty.json"])
async def terminal_task(ws: Workspace, tries: int = 4, rounds: int = 2) -> dict:
    if missing := unfit(await annotate(ws)):
        raise Reject(f"annotation: {'; '.join(missing)}")
    await rewrite(ws)
    for number in range(1, rounds + 1):
        tiers = await verify(ws, [in_the_top_two_tiers])
        tiers.require()
        built = await build(ws, remarks(tiers))
        evolved = await evolve(ws, remarks(built.report))
        made = {"round": number, "build_attempts": built.attempts, "evolve_attempts": evolved.attempts}
        difficulty, trials = await calibrate(ws, tries, made)
        if difficulty["chosen"] is None:
            raise Reject("difficulty: solvers failed at each variant because of a flaw in its wording")
        if difficulty["pass_rate"] < 1:
            return difficulty
        if number < rounds:
            await harden(ws, trials, remarks(evolved.report))
            ws.remove("variants/")
    raise Reject("difficulty: every fair variant was solved every time, so the task is too simple")


@step(needs="thread.json", makes=["labels.json", "seed.md"])
async def annotate(ws: Workspace) -> dict:
    """Label the thread, and keep the question and one good answer."""
    thread = ws.json("thread.json")
    question = f"# {thread['title']}\n\nTags: {', '.join(thread['tags'])}\n\n{thread['question']['text']}"
    answers = [f"## Answer {number}\n\n{answer['text']}" for number, answer in enumerate(thread["answers"], 1)]
    schema = json.loads((HERE / "labels.schema.json").read_text())
    schema["properties"]["best_answer"] = {"type": "integer", "enum": list(range(1, len(answers) + 1))}
    labels = await judge.ask(prompt("annotate") + "\n\n".join([question, *answers]), schema=schema)
    ws.write_json("labels.json", labels)
    ws.write("seed.md", f"{question}\n\n{answers[labels['best_answer'] - 1]}\n")
    return labels


@step(needs="seed.md", makes="spec.md")
async def rewrite(ws: Workspace) -> None:
    await author.work(ws, prompt("rewrite"), makes="spec.md", until=[unchanged(ws, *POSTS)])


@step(needs="spec.md", makes="task/")
async def build(ws: Workspace, remarks: str) -> Work:
    """Have the environment, the tests and a solution made and repaired. `remarks` are the judge's on `spec.md`."""
    ws.copy(HERE / "template", "task")
    ws.write("task/SOURCE.md", source(ws.json("thread.json")))
    return await author.work(
        ws,
        prompt("build") + remarks,
        makes=["task/instruction.md", "task/solution/solve.sh", "task/tests/test_outputs.py"],
        until=[
            unchanged(ws, *POSTS, "spec.md", *READY),
            (valid.at("task"), is_plain_text.at("task"), has_five_to_ten_tests.at("task")),
            (oracle_passes.at("task"), noop_fails.at("task")),
            is_a_good_task,
        ],
    )


@step(needs="task/", makes=["task/", "variants/"])
async def evolve(ws: Workspace, remarks: str) -> Work:
    """Take the hints out of the instruction, step by step, and make one test suite that suits all variants."""
    ws.copy("task/instruction.md", "variants/1.md")
    frozen = [*POSTS, "spec.md", "task/instruction.md", "task/environment/", "task/solution/", *READY]
    return await author.work(
        ws,
        prompt("evolve") + remarks,
        makes=[f"variants/{number}.md" for number in VARIANTS],
        until=[
            unchanged(ws, *frozen),
            (is_plain_text.at("task"), has_five_to_ten_tests.at("task")),
            (oracle_passes.at("task"), noop_fails.at("task")),
            is_one_task,
        ],
    )


@step(needs=["task/", "variants/"], makes=["task/instruction.md", "difficulty.json"])
async def calibrate(ws: Workspace, tries: int, made: dict) -> tuple[dict, Workspace | None]:
    """Let a solver try each variant, and put the hardest fair one into the task. Return its trials too."""
    tried, logs = [], {}
    for number in VARIANTS:
        variant = ws.fork()
        variant.copy(f"variants/{number}.md", "task/instruction.md")
        trials = await solve(variant.at("task"), solver, times=tries, replacements=tries)
        logs[number] = trials.logs
        tried.append({"variant": number, "passes": trials.passes, "tries": trials.valid, "pass_rate": trials.pass_rate})
        if trials.passes < trials.valid:
            found = await investigate(variant, trials.logs)
            if found["verdict"] == "flaw_in_task":
                raise Reject(f"difficulty: the tests or the environment have a flaw: {found['why']}")
            tried[-1] |= {"failures": found["verdict"], "why": found["why"]}
    best = choose(tried)
    if best:
        ws.copy(f"variants/{best['variant']}.md", "task/instruction.md")
    difficulty = {
        "chosen": best and best["variant"],
        "pass_rate": best and best["pass_rate"],
        "variants": tried,
        **made,
    }
    ws.write_json("difficulty.json", difficulty)
    return difficulty, logs.get(difficulty["chosen"])


@step
async def investigate(ws: Workspace, trials: Workspace) -> dict:
    """Why trials of this variant failed: because it is hard, or because of a flaw, and where that is."""
    return await investigator.chat(ws, reading={"trials": trials}).say(prompt("failures"), schema=VERDICT)


@step(needs="spec.md", makes="spec.md")
async def harden(ws: Workspace, trials: Workspace, remarks: str) -> None:
    """Every solver got through, so have the author make the specification harder. Then all is built again from it."""
    until = [(unchanged(ws, *POSTS), is_rewritten.bind(before=ws.read("spec.md")))]
    await author.work(ws, prompt("harden") + remarks, makes="spec.md", until=until, reading={"trials": trials})


def prompt(name: str) -> str:
    return (HERE / "prompts" / f"{name}.md").read_text()


def source(thread: dict) -> str:
    """Where the task comes from, and its licence. The licence of the posts wants this to go with it."""

    def linked(licence: str) -> str:
        return f"[{licence}](https://creativecommons.org/licenses/by-sa/{licence.split()[-1]}/)"

    site = urlsplit(thread["question"]["link"]).hostname
    if site == "serverfault.com":
        site = "Server Fault, a site of the Stack Exchange network"
    lines = [
        f'This task was made from the thread "{thread["title"]}" on {site}, and is changed a lot. '
        f"It is under {linked('CC BY-SA 4.0')}. The posts:\n"
    ]
    for post in (thread["question"], *thread["answers"]):
        author = f"[{post['author']}]({post['author_link']})" if "author_link" in post else post["author"]
        lines.append(f"- {post['link']} by {author}, {linked(post['licence'])}")
    return "\n".join(lines) + "\n"
