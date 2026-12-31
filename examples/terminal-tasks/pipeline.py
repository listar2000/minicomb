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

from minicomb import Agent, Reject, Version, Work, Workspace, step, verify
from minicomb.components import name_task, prompts
from minicomb.harbor import noop_fails, oracle_passes, solve, valid

HERE = Path(__file__).parent
VARIANTS = (1, 2, 3)  # from the most hints to the fewest
VERDICTS = ["flaw_in_task", "flaw_in_wording", "hard"]  # why a variant failed, as prompts/why_it_failed.md explains
VERDICT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["why", "verdict"],
    "properties": {"why": {"type": "string"}, "verdict": {"type": "string", "enum": VERDICTS}},
}

author = Agent("author")
solver = Agent("solver")
investigator = Agent("investigator")
prompt = prompts(HERE / "prompts")


@step(input="thread.json", writes=["task-*/", "variants/", "difficulty.json"])
async def terminal_task(ws: Workspace, tries: int = 4, rounds: int = 2) -> dict:
    if missing := unfit(await annotate(ws)):
        raise Reject(f"annotation: {'; '.join(missing)}")
    await rewrite(ws)
    for round_number in range(1, rounds + 1):
        tiers = await verify(ws, [in_the_top_two_tiers])
        tiers.require()
        built = await build(ws, remarks(tiers))
        evolved = await evolve(ws, remarks(built.report))
        made = {"round": round_number, "build_attempts": built.attempts, "evolve_attempts": evolved.attempts}
        difficulty, logs = await calibrate(ws, tries, made)
        if difficulty["chosen"] is None:
            raise Reject("difficulty: solvers failed at each variant because of a flaw in its wording")
        if difficulty["pass_rate"] < 1:
            # A solver may see the name of its task, and the title of the thread can name the cause.
            await ws.copy("task", await name_task(ws, "terminal"))
            return difficulty
        if round_number < rounds:
            await make_harder(ws, logs, remarks(evolved.report))
            await ws.remove("variants/")
    raise Reject("difficulty: every fair variant was solved every time, so the task is too simple")


@step(writes=["labels.json", "seed.md"])
async def annotate(ws: Workspace) -> dict:
    """Label the thread, and keep the question and one good answer."""
    thread = await ws.json("thread.json")
    question = f"# {thread['title']}\n\nTags: {', '.join(thread['tags'])}\n\n{thread['question']['text']}"
    answers = [f"## Answer {number}\n\n{answer['text']}" for number, answer in enumerate(thread["answers"], 1)]
    schema = json.loads((HERE / "labels.schema.json").read_text())
    schema["properties"]["best_answer"] = {"type": "integer", "enum": list(range(1, len(answers) + 1))}
    labels = await judge.ask(prompt("annotate") + "\n\n".join([question, *answers]), schema=schema)
    await ws.write_json("labels.json", labels)
    await ws.write("seed.md", f"{question}\n\n{answers[labels['best_answer'] - 1]}\n")
    return labels


@step(writes="spec.md")
async def rewrite(ws: Workspace) -> None:
    await author.work(ws, prompt("rewrite"), writes="spec.md")


@step(writes="task/")
async def build(ws: Workspace, feedback: str) -> Work:
    """Build the environment, tests and solution using the judge's feedback on `spec.md`."""
    await ws.copy(HERE / "template", "task")
    await ws.write("task/SOURCE.md", source(await ws.json("thread.json")))
    return await author.work(
        ws,
        prompt("build") + feedback,
        writes=["task/", "!task/task.toml", "!task/tests/test.sh", "!task/SOURCE.md"],
        until=[
            (valid.at("task"), is_plain_text.at("task"), has_five_to_ten_tests.at("task")),
            (oracle_passes.at("task"), noop_fails.at("task")),
            is_a_good_task,
        ],
    )


@step(writes=["task/tests/", "variants/"])
async def evolve(ws: Workspace, feedback: str) -> Work:
    """Take the hints out of the instruction, step by step, and make one test suite that suits all variants."""
    await ws.copy("task/instruction.md", "variants/1.md")
    return await author.work(
        ws,
        prompt("evolve") + feedback,
        writes=["task/tests/test_outputs.py", *(f"variants/{number}.md" for number in VARIANTS)],
        until=[
            (is_plain_text.at("task"), has_five_to_ten_tests.at("task")),
            (oracle_passes.at("task"), noop_fails.at("task")),
            is_one_task,
        ],
    )


@step(writes=["task/instruction.md", "difficulty.json"])
async def calibrate(ws: Workspace, tries: int, made: dict) -> tuple[dict, Version | None]:
    """Try each variant. Keep the hardest fair one in the task. Return the difficulty and its trial logs."""
    tried, logs_by_variant = [], {}
    for number in VARIANTS:
        variant = ws.fork()
        await variant.copy(f"variants/{number}.md", "task/instruction.md")
        trials = await solve(variant.at("task"), solver, times=tries, replacements=tries)
        logs_by_variant[number] = trials.logs
        tried.append({"variant": number, "passes": trials.passes, "tries": trials.valid, "pass_rate": trials.pass_rate})
        if trials.passes < trials.valid:
            found = await why_it_failed(variant, trials.logs)
            if found["verdict"] == "flaw_in_task":
                raise Reject(f"difficulty: the tests or the environment have a flaw: {found['why']}")
            tried[-1] |= {"failures": found["verdict"], "why": found["why"]}
    best = choose(tried)
    if best:
        await ws.copy(f"variants/{best['variant']}.md", "task/instruction.md")
    difficulty = {
        "chosen": best and best["variant"],
        "pass_rate": best and best["pass_rate"],
        "variants": tried,
        **made,
    }
    await ws.write_json("difficulty.json", difficulty)
    return difficulty, logs_by_variant.get(difficulty["chosen"])


@step
async def why_it_failed(ws: Workspace, logs: Version) -> dict:
    """Return the investigator's verdict on this variant and the reason for it.

    `minicomb.components.harbor.explain_failures` asks what went wrong in each failed trial. Here the investigator
    compares all the trials to tell a hard task from a flaw in the wording, the tests or the environment.
    """
    session = investigator.session(ws, writes=(), reading={"trials": logs})
    return await session.say(prompt("why_it_failed"), schema=VERDICT_SCHEMA)


@step(writes="spec.md")
async def make_harder(ws: Workspace, logs: Version, feedback: str) -> None:
    """When every fair variant was solved every time, ask the author to make the problem in `spec.md` harder.
    The step returns nothing and leaves the new specification for the next round to rebuild the task and its variants.

    `minicomb.components.harbor.harden` copies back only the task folder, so the new `spec.md` would be lost.
    """
    until = [is_rewritten.bind(before=await ws.read("spec.md"))]
    await author.work(ws, prompt("make_harder") + feedback, writes="spec.md", until=until, reading={"trials": logs})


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
        post_author = f"[{post['author']}]({post['author_link']})" if "author_link" in post else post["author"]
        lines.append(f"- {post['link']} by {post_author}, {linked(post['licence'])}")
    return "\n".join(lines) + "\n"
