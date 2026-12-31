"""Rubrics: when one passes, which judges are believed, and what a judge gets to see."""

import json

import pytest

from minicomb import LLM, Agent, Rubric, step, verify
from tests.support.world import score

CRITERIA = {"clear": "A child can follow it.", "true": "It says nothing false."}
PAGE = {"page.md": "Rain is water\nthat falls from clouds.", "notes/private.md": "Nobody should see this."}
QUOTE = ("page.md", "Rain is water")


async def results_of(world, verdicts, **limits):
    """Judge `PAGE` with one new rubric, once for each verdict, and return the results."""
    results = []

    @step
    async def pipeline(ws):
        rubric = Rubric(LLM("judge"), CRITERIA, **limits)
        for _ in verdicts:
            results.extend((await verify(ws, [rubric])).results)

    asked = iter(verdicts)
    world.llm("judge", lambda request: next(asked) if len(verdicts) > 1 else verdicts[0])
    item = await world.run_one(pipeline, PAGE)
    assert item.status == "done", item.reason
    return results


async def test_every_criterion_needs_full_points_unless_told_otherwise(world):
    full = {"clear": score(3, QUOTE), "true": score(3, QUOTE)}
    short = {"clear": score(3, QUOTE), "true": score(2, QUOTE, why="Fog is also water.")}

    passed, failed = await results_of(world, [full, short], points=3)

    assert (passed.passed, passed.problems) == (True, ())
    assert failed.passed is False
    assert failed.scores == {"clear": 3, "true": 2}
    (problem,) = failed.problems
    assert "true" in problem and "Fog is also water." in problem


async def test_minimums_decide_when_a_rubric_passes(world):
    def verdict(clear, true):
        return {"clear": score(clear, QUOTE), "true": score(true, QUOTE)}

    enough, low_total, low_one = await results_of(
        world, [verdict(3, 2), verdict(2, 2), verdict(3, 1)], points=3, minimum_each=2, minimum_total=5
    )

    assert (enough.passed, enough.problems) == (True, ())
    assert (low_total.passed, len(low_total.problems)) == (False, 2)
    assert (low_one.passed, len(low_one.problems)) == (False, 1)
    assert len({len(request.messages) for request in world.requests("judge")}) == 1, "each judgement is a new session"


def test_a_rubric_that_could_never_decide_anything_is_refused():
    judge = LLM("judge")

    Rubric(judge, CRITERIA, points=3, minimum_each=3, minimum_total=6)
    for criteria, limits in [
        ({}, {}),
        (CRITERIA, {"points": 3, "minimum_each": 4}),
        (CRITERIA, {"points": 3, "minimum_total": 7}),
        (CRITERIA, {"minimum_each": -1}),
    ]:
        with pytest.raises(ValueError):
            Rubric(judge, criteria, **limits)


async def test_a_quote_that_is_not_in_the_files_goes_back_to_the_judge(world):
    @step
    async def pipeline(ws):
        return (await verify(ws, [Rubric(LLM("judge"), CRITERIA)])).passed

    honest = {"clear": score(1, ("page.md", "water that  falls")), "true": score(1, QUOTE)}
    invented = {**honest, "clear": score(1, ("page.md", "Rain is made by dragons"))}
    unquoted = {**honest, "true": score(1)}
    world.llm("judge", [invented, unquoted, honest])
    item = await world.run_one(pipeline, PAGE)

    assert item.value is True, item.reason
    first, second, third = world.requests("judge")
    assert len(first.messages) < len(second.messages) < len(third.messages), "it is one session"
    assert "Rain is made by dragons" in second.messages[-1].text
    assert "true" in third.messages[-1].text


async def test_a_judge_that_keeps_one_wrong_quote_beside_a_right_one_is_believed(world):
    stubborn = {"clear": score(1, QUOTE, ("page.md", "Snow.")), "true": score(1, QUOTE)}

    (result,) = await results_of(world, [stubborn])

    assert result.passed
    assert len(world.requests("judge")) == 4, "it had its three chances to correct the quote"


async def test_a_judge_that_cannot_be_trusted_fails_the_item(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", until=[Rubric(LLM("judge"), CRITERIA)])

    world.agent("writer", lambda reply: reply.write("page.md", "Rain."))
    world.llm("judge", lambda request: {"clear": score(1, ("page.md", "Snow.")), "true": score(0)})
    item = await world.run_one(pipeline)

    assert item.status == "failed"
    assert len(world.requests("judge")) == 4, "the question, and three corrections"
    assert len(world.replies("writer")) == 1, "the files may be fine, so the writer hears nothing"


async def test_an_agent_judge_finds_only_what_it_sees_and_changes_nothing(world):
    @step
    async def pipeline(ws):
        rubric = Rubric(Agent("judge"), CRITERIA, sees="page.md", instruction="Judge as a farmer would.")
        return (await verify(ws, [rubric])).passed

    def judge(reply):
        assert [path.name for path in reply.folder.iterdir()] == ["page.md"]
        quote = ("page.md", reply.read("page.md"))
        reply.write("page.md", "Mine now.")
        reply.write("verdict.md", "Good.")
        return {"clear": score(1, quote), "true": score(1, quote)}

    world.agent("judge", judge)
    item = await world.run_one(pipeline, PAGE)

    assert item.value is True, item.reason
    assert item.files == PAGE
    (reply,) = world.replies("judge")
    assert "A child can follow it." in reply.message and "Judge as a farmer would." in reply.message
    assert (len(world.sandboxes), world.open_sandboxes) == (1, 0)


async def test_an_llm_judge_gets_only_the_files_it_sees_and_can_take(world):
    @step
    async def pipeline(ws):
        rubric = Rubric(LLM("judge"), CRITERIA, sees=await ws.json("sees.json"))
        return list((await verify(ws, [rubric.at("site")])).problems)

    world.llm("judge", lambda request: {"clear": score(1, QUOTE), "true": score(1, QUOTE)})
    files = {f"site/{name}": text for name, text in PAGE.items()}
    files |= {"site/big.txt": "x" * 257 * 1024, "site/image.png": b"\x89PNG\xff"}
    items = await world.run(
        pipeline,
        {
            "fits": {**files, "sees.json": ["page.md"]},
            "large": {**files, "sees.json": ["page.md", "big.txt"]},
            "image": {**files, "sees.json": ["page.md", "*.png"]},
            "lacks": {**files, "sees.json": ["page.md", "summary.md"]},
        },
    )

    statuses = {name: item.status for name, item in items.items()}
    assert statuses == {"fits": "done", "large": "failed", "image": "failed", "lacks": "done"}
    assert items["fits"].value == []
    (problem,) = items["lacks"].value
    assert problem.startswith("site: ") and "summary.md" in problem
    assert "big.txt" in items["large"].reason and "image.png" in items["image"].reason
    (request,) = world.requests("judge")
    sent = json.dumps([message.text for message in request.messages])
    assert "that falls from clouds." in sent
    assert "Nobody should see this." not in sent
