"""Whole pipelines, as their authors would write them. They prove that the parts fit together.

Each is a small version of a shape that real pipelines have. The first is also interrupted halfway and resumed.
"""

import asyncio
import json
import re

from minicomb import LLM, Agent, Reject, Rubric, check, open_sandbox, step, unchanged, verify
from minicomb.harbor import solve
from tests.support.world import score

# Research a topic, write a page, then judge and revise it for at most two rounds. Deliver the page with its last
# verdict, good or not.


def field_guide(world):
    """The pipeline, with a scout that finds one more fact each turn and an editor that is hard to please."""

    @check
    def enough_facts(ws, minimum=1):
        found = len(ws.json("facts.json"))
        if found < minimum:
            yield f"facts.json has {found} facts and needs {minimum}"

    quality = Rubric(
        LLM("editor"),
        {"vivid": "The reader can picture the bird.", "true": "Every sentence rests on facts.json."},
        points=3,
        minimum_each=2,
        reading=["page.md", "facts.json"],
    )

    @step(needs="bird.json", makes="plan.json")
    async def prepare(ws):
        bird = ws.json("bird.json")
        ws.write_json("plan.json", {"name": bird["name"].title(), "facts": bird["facts"]})

    @step(needs="plan.json", makes="facts.json")
    async def research(ws):
        minimum = ws.json("plan.json")["facts"]
        await Agent("scout").work(ws, "Collect facts in facts.json.", until=[enough_facts.bind(minimum=minimum)])

    @step(makes=["guide/page.md", "guide/verdict.json"])
    async def deliver(ws, verdict):
        ws.copy("page.md", "guide/page.md")
        ws.write_json("guide/verdict.json", verdict)

    @step(needs="bird.json")
    async def field_guide(ws, rounds=2):
        await prepare(ws)
        await research(ws)
        await Agent("writer").work(ws, "Write page.md from facts.json.", makes="page.md")
        for _ in range(rounds):
            report = await verify(ws, [quality])
            if report.passed:
                break
            await Agent("writer").work(ws, "Revise page.md:\n" + "\n".join(report.problems), makes="page.md")
        else:
            report = await verify(ws, [quality])
        await deliver(ws, {"good_enough": report.passed, "scores": dict(report.results[0].scores)})
        return {"good_enough": report.passed}

    def scout(turn):
        facts = turn.read("facts.json").count("fact") if turn.exists("facts.json") else 0
        turn.write("facts.json", json.dumps([f"fact {n}" for n in range(facts + 1)]))

    def writer(turn):
        version = int(turn.read("page.md").split()[-1]) + 1 if turn.exists("page.md") else 1
        turn.write("page.md", f"The heron, version {version}")

    def editor(request):
        version = re.search(r"The heron, version \d", request.messages[-1].text)[0]
        vivid = score(1, ("page.md", version), why=f"{version} has no colours.")
        return {"vivid": vivid, "true": score(3, ("facts.json", "fact 1"))}

    world.agent("scout", scout)
    world.agent("writer", writer)
    world.llm("editor", editor)
    return field_guide


HERON = {"heron": {"bird.json": {"name": "heron", "facts": 2}}}
HERON_GUIDE = {
    "bird.json": '{"name": "heron", "facts": 2}',
    "facts.json": '["fact 0", "fact 1"]',
    "page.md": "The heron, version 3",
    "guide/page.md": "The heron, version 3",
}


def without_written_json(files):
    return {name: text for name, text in files.items() if name not in {"plan.json", "guide/verdict.json"}}


async def test_judge_and_revise_for_two_rounds_then_deliver_with_the_last_verdict(world):
    items = await world.run(field_guide(world), HERON)

    heron = items["heron"]
    assert heron.status == "done", heron.reason
    assert heron.value == {"good_enough": False}
    assert without_written_json(heron.files) == HERON_GUIDE
    assert '"vivid": 1' in heron.files["guide/verdict.json"]
    assert "facts.json has 1 facts and needs 2" in world.turns("scout")[1].message
    assert "The heron, version 2 has no colours." in world.turns("writer")[2].message
    assert (len(world.turns("scout")), len(world.turns("writer")), len(world.requests("editor"))) == (2, 3, 3)


async def test_a_pipeline_interrupted_in_a_round_resumes_in_that_round(world):
    pipeline = field_guide(world)

    await world.interrupt(pipeline, HERON, agent="writer", turn=2)
    assert "heron" not in world.outcomes(), "it has not ended"
    assert (len(world.turns("scout")), len(world.requests("editor"))) == (2, 1)
    items = await world.run(pipeline, HERON)

    heron = items["heron"]
    assert heron.status == "done", heron.reason
    assert without_written_json(heron.files) == HERON_GUIDE
    assert (len(world.turns("scout")), len(world.turns("writer")), len(world.requests("editor"))) == (2, 4, 3)
    assert world.open_sandboxes == 0


# Build a task, then measure it with a solver and have a reviewer judge each failed trial. Every way out has a name.


def puzzle():
    setter, reviewer, solver = Agent("setter"), Agent("reviewer"), Agent("solver")

    @check
    def sound(ws):
        if "answer.txt" not in ws.read("task/instruction.md"):
            yield "task/instruction.md never says where the answer goes"

    @check
    def explained(ws):
        if not ws.exists("notes/changes.md"):
            yield "notes/changes.md is missing; say what you changed"

    @check
    def judges_each(ws, failed=()):
        verdicts = ws.json("notes/verdicts.json")
        for trial in failed:
            if trial not in verdicts:
                yield f"notes/verdicts.json does not judge {trial}"

    @check
    async def sound_if_revised(ws):
        if "revise" in ws.json("notes/verdicts.json").values():
            for problem in (await verify(ws, [(sound, explained)])).problems:
                yield problem

    @step(needs="idea.txt", makes="task/")
    async def build(ws):
        await setter.work(ws, "Turn idea.txt into a task.", until=[sound])

    @step(makes="notes/")
    async def review(ws, failed, logs):
        until = [judges_each.bind(failed=failed), sound_if_revised]
        try:
            await reviewer.work(ws, "Judge each failed trial.", reading={"trials": logs}, until=until, attempts=2)
        except Reject as rejection:
            ws.adopt(rejection.workspace, "notes/")
            return "disputed"
        return "revised" if "revise" in ws.json("notes/verdicts.json").values() else "fair"

    @step
    async def puzzle(ws, rounds=2):
        await build(ws)
        for _ in range(rounds):
            trials = await solve(ws.at("task"), solver, times=3, replacements=1)
            if trials.pass_rate > 0.5:
                await setter.work(ws, "Every solver finds it easy. Make it harder.", until=[sound])
                continue
            failed = [f"trial-{n}" for n, trial in enumerate(trials.trials, 1) if trial.valid and not trial.passed]
            verdict = await review(ws, failed=failed, logs=trials.logs)
            if verdict == "fair":
                return {"status": "ready", "trials": trials.valid, "failed": failed}
            if verdict == "disputed":
                return {"status": "disputed"}
        return {"status": "still_too_easy"}

    return puzzle


async def test_solver_trials_and_a_reviewer_lead_to_one_of_several_endings(world):
    rewards = {
        "clock 1": [1, None, 1, 1],
        "clock 2": [0, 1, 0],
        "maze 1": [0, 0, 1],
        "riddle 1": [1, 1, 1],
        "riddle 2": [1, 0, 1],
    }

    def setter(turn):
        name, version = turn.read("idea.txt"), 1
        if turn.exists("task/instruction.md"):
            version = 1 + int(turn.read("task/instruction.md").split()[1])
        turn.write("task/instruction.md", f"{name} {version} : write the answer to answer.txt")

    def trial(run):
        return rewards[" ".join((run.task / "instruction.md").read_text().split()[:2])].pop(0)

    def reviewer(turn):
        failed = [log.parent.name for log in turn.reading.glob("trials/*/reward.txt") if log.read_text() == "0"]
        if turn.read("idea.txt") == "maze":
            turn.write("task/instruction.md", "maze 2 : good luck")
            turn.write("notes/changes.md", f"Change {turn.number}")
            turn.write("notes/verdicts.json", json.dumps(dict.fromkeys(failed, "revise")))
        else:
            judged = failed if turn.number == 2 else sorted(failed)[:1]
            turn.write("notes/verdicts.json", json.dumps(dict.fromkeys(judged, "fair")))

    world.agent("setter", setter)
    world.agent("reviewer", reviewer)
    world.agent("solver")
    world.trials(trial)
    items = await world.run(puzzle(), {name: {"idea.txt": name} for name in ["clock", "maze", "riddle"]})

    assert {name: item.value for name, item in items.items()} == {
        "clock": {"status": "ready", "trials": 3, "failed": ["trial-1", "trial-3"]},
        "maze": {"status": "disputed"},
        "riddle": {"status": "still_too_easy"},
    }
    assert not any(rewards.values()), "every trial was run, and the invalid one was replaced"
    messages = [turn.message for turn in world.turns("reviewer") if turn.number == 2]
    assert sum("does not judge trial-3" in message for message in messages) == 1
    assert sum("never says where the answer goes" in message for message in messages) == 1
    assert "notes/changes.md" not in items["clock"].files, "an unrevised task need not explain a change"
    assert items["maze"].files["notes/changes.md"] == "Change 2"
    assert items["maze"].files["task/instruction.md"] == "maze 1 : write the answer to answer.txt"


# An agent writes a recipe, and a check builds it in a sandbox and brings the result back.


def bakery():
    @check(keeps=["logs/", "loaf/"])
    async def bakes(ws):
        if ws.exists("unsupported.md"):
            return
        async with open_sandbox(build=ws.at("recipe"), network=False) as sandbox:
            result = await sandbox.exec("bash /recipe/bake.sh", timeout_s=10)
            if result.exit_code == 0:
                await sandbox.download("/recipe/loaf", ws.path / "loaf")
        ws.write("logs/bake.log", result.stdout + result.stderr)
        if result.exit_code:
            yield f"recipe/bake.sh ended with {result.exit_code}; read logs/bake.log"

    @step(needs="pantry/flour.txt")
    async def bakery(ws):
        until = [unchanged(ws, "pantry/"), bakes]
        await Agent("baker").work(ws, "Write recipe/, or say in unsupported.md why you cannot.", until=until)
        if ws.exists("unsupported.md"):
            return {"status": "unsupported", "why": ws.read("unsupported.md")}
        return {"status": "baked"}

    return bakery


async def test_a_check_builds_what_the_agent_wrote_and_promotes_the_result(world):
    def baker(turn):
        if turn.read("pantry/flour.txt") == "gravel":
            turn.write("unsupported.md", "Gravel does not bake.")
        elif turn.number == 1:
            turn.write("recipe/Dockerfile", "FROM bread\nCOPY . /recipe\n")
            turn.write(
                "recipe/bake.sh", 'cd "$(dirname "$0")" && mkdir loaf && cat flour.txt salt.txt > loaf/bread.txt'
            )
            turn.write("recipe/flour.txt", "rye")
            turn.write("pantry/flour.txt", "wheat")
        elif turn.number == 2:
            turn.write("pantry/flour.txt", "rye")
        elif "salt.txt" in turn.read("logs/bake.log"):
            turn.write("recipe/salt.txt", " and salt")

    world.agent("baker", baker)
    items = await world.run(bakery(), {"rye": {"pantry/flour.txt": "rye"}, "gravel": {"pantry/flour.txt": "gravel"}})

    rye, gravel = items["rye"], items["gravel"]
    assert rye.value == {"status": "baked"}, rye.reason
    assert (rye.files["loaf/bread.txt"], rye.files["pantry/flour.txt"]) == ("rye and salt", "rye")
    assert gravel.value == {"status": "unsupported", "why": "Gravel does not bake."}
    messages = [turn.message for turn in world.turns("baker") if turn.number > 1]
    assert "pantry/flour.txt" in messages[0]
    assert "read logs/bake.log" in messages[1]
    assert len(messages) == 2
    assert world.open_sandboxes == 0


# Three drafts at the same time, each in a fork. A judge scores them, and the best replaces the workspace.


async def test_three_drafts_are_written_at_once_and_the_best_is_kept(world):
    quality = Rubric(LLM("judge"), {"vivid": "It paints a picture."}, points=3)

    @step(makes="poem.md")
    async def draft(ws):
        await Agent("poet").work(ws, "Write poem.md.")

    @step
    async def best(ws, drafts):
        reports = [await verify(fork, [quality]) for fork in drafts]
        points = [report.results[0].scores["vivid"] for report in reports]
        ws.adopt(drafts[points.index(max(points))])
        return points

    @step
    async def pipeline(ws):
        drafts = [ws.fork() for _ in range(3)]
        await asyncio.gather(*(draft(fork) for fork in drafts))
        return sorted(await best(ws, drafts))

    all_writing = asyncio.Barrier(3)

    async def poet(turn):
        await asyncio.wait_for(all_writing.wait(), 5)
        turn.write("poem.md", f"Poem {turn.chat}")

    def judge(request):
        poem = re.search(r"Poem \d", request.messages[-1].text)[0]
        return {"vivid": score({"Poem 1": 1, "Poem 2": 3, "Poem 3": 2}[poem], ("poem.md", poem))}

    world.agent("poet", poet)
    world.llm("judge", judge)
    item = await world.run_one(pipeline, {"topic.md": "Rain"})

    assert item.value == [1, 2, 3], item.reason
    assert item.files == {"topic.md": "Rain", "poem.md": "Poem 2"}
