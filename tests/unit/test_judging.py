"""Judging: which quotes count, where a judge looks, and when it is asked again."""

import pytest

from minicomb import LLM, Agent, Rubric, step, verify
from minicomb.cli import main
from tests.support.world import score

PAGE = {"page.md": "Rain falls\nfrom the clouds.", "notes/one.md": "", "private.md": "Snow is cold."}


@pytest.mark.parametrize(
    ("file", "text", "counts"),
    [
        ("page.md", "fallsfrom\tthe\n", True),
        ("page.md", " \n", False),
        ("notes/../private.md", "Snow is cold.", False),
    ],
)
async def test_a_quote_may_differ_only_in_white_space_and_names_a_file_the_judge_got(world, file, text, counts):
    @step
    async def pipeline(ws):
        await verify(ws, [Rubric(LLM("judge"), {"clear": "A child can follow it."}, sees=["page.md", "notes/"])])

    world.llm("judge", lambda request: {"clear": score(1, (file, text))})
    item = await world.run_one(pipeline, PAGE)

    assert item.status == ("done" if counts else "failed"), item.reason
    assert len(world.requests("judge")) == (1 if counts else 4)


async def test_the_page_of_an_attempt_says_why_a_judge_had_to_answer_again(world, capsys):
    @step
    async def pipeline(ws):
        await verify(ws, [Rubric(LLM("judge"), {"clear": "A child can follow it."}, sees="page.md")])

    world.llm("judge", [{"clear": score(1, ("page.md", text))} for text in ("Snow falls", "Rain falls")])
    assert (await world.run_one(pipeline, PAGE)).status == "done"

    main(["show", "item", "1", "--records", str(world.records)])
    assert 'clear: page.md does not say "Snow falls"' in capsys.readouterr().out


@pytest.mark.parametrize(
    "wrong",
    [
        {"clear": score(3, ("page.md", "Rain")), "true": score(0)},
        {"clear": score(2, ("page.md", "Rain"))},
    ],
    ids=["more points than there are", "no word on a criterion"],
)
async def test_a_verdict_that_does_not_fit_the_rubric_goes_back_to_the_judge(world, wrong):
    @step
    async def pipeline(ws):
        criteria = {"clear": "A child can follow it.", "true": "It says nothing false."}
        (result,) = (await verify(ws, [Rubric(LLM("judge"), criteria, points=2, minimum_total=3)])).results
        return [result.passed, result.scores]

    world.llm("judge", [wrong, {"clear": score(2, ("page.md", "Rain")), "true": score(0)}])
    item = await world.run_one(pipeline, PAGE)

    assert item.value == [False, {"clear": 2, "true": 0}], item.reason


async def test_an_agent_hears_what_a_rubric_still_needs_and_what_is_good_already(world):
    @step
    async def pipeline(ws):
        criteria = {"clear": "A child can follow it.", "true": "It says nothing false."}
        rubric = Rubric(LLM("judge"), criteria, points=5, minimum_each={"true": 3}, minimum_total=9)
        await Agent("writer").work(ws, "Improve en/page.md.", until=[rubric.at("en")])

    quote = ("page.md", "Rain")
    world.agent("writer", lambda reply: "Done.")
    world.llm("judge", [{"clear": score(5, quote, why="Short words."), "true": score(n, quote)} for n in (2, 4)])
    item = await world.run_one(pipeline, {"en/page.md": "Rain falls."})

    assert item.status == "done", item.reason
    problems, _, note = world.replies("writer")[1].message.partition("\n\nen: rubric gives 7 of 10 points")
    assert "- en: true: 2 of 5 points" in problems
    needed, good = note.split("good already")
    assert "needs 9 in all and at least 3 for true" in needed
    assert "Short words." in good and "true" not in good


@pytest.mark.parametrize(
    ("total", "problems"),
    [
        (0, ["true: 3 of 5 points, and it needs 4,", "clear: 4 of 5 points, which is enough,"]),
        (13, ["true: 3 of 5 points, and it needs 4,", "clear: 4 of 5 points for"]),
    ],
)
async def test_what_a_rubric_fails_for_comes_first_with_the_passages_that_the_judge_means(world, total, problems):
    results = []

    @step
    async def pipeline(ws):
        criteria = {"clear": "A child can follow it.", "true": "It says nothing false.", "short": "It is short."}
        rubric = Rubric(LLM("judge"), criteria, points=5, minimum_each=4, minimum_total=total)
        results.extend((await verify(ws, [rubric])).results)

    right, wrong = ("page.md", "Rain falls\nfrom"), ("page.md", "Rain is wet.")
    false = score(3, right, wrong, why="Rain rises first.")
    world.llm("judge", lambda request: {"clear": score(4, right), "true": false, "short": score(5, right)})
    item = await world.run_one(pipeline, PAGE)

    assert item.status == "done", item.reason
    (result,) = results
    assert [told[: len(start)] for told, start in zip(result.problems, problems, strict=True)] == problems
    assert result.problems[0].endswith('Rain rises first. The judge quotes page.md: "Rain falls from"')
    assert result.reasons["true"] == "Rain rises first."


async def test_a_criterion_can_have_a_minimum_of_its_own(world):
    @step
    async def pipeline(ws):
        criteria = {"clear": "A child can follow it.", "true": "It says nothing false."}
        rubric = Rubric(LLM("judge"), criteria, points=2, minimum_each={"true": 2})
        return [(await verify(ws, [rubric])).passed for _ in range(2)]

    quote = ("page.md", "Rain")
    verdicts = [(0, 2), (2, 1)]
    world.llm("judge", [{"clear": score(clear, quote), "true": score(true, quote)} for clear, true in verdicts])

    assert (await world.run_one(pipeline, PAGE)).value == [True, False]
    with pytest.raises(ValueError, match="minimum_each"):
        Rubric(LLM("judge"), {"clear": "A child can follow it."}, minimum_each={"cleer": 1})


async def test_at_moves_a_copy_of_the_rubric(world):
    rubric = Rubric(LLM("judge"), {"clear": "A child can follow it."}, sees="page.md")
    group = (rubric, rubric.at("."), rubric.at("site").at("museum"))

    @step
    async def pipeline(ws):
        return list((await verify(ws, [group])).problems)

    item = await world.run_one(pipeline)

    here, dot, moved = item.value
    assert (dot, moved) == (here, f"museum/site: {here}")


@pytest.mark.parametrize("writes", ["page.md", None], ids=["with writes", "without"])
async def test_a_loop_returns_what_the_judge_said_last(world, writes):
    @step
    async def pipeline(ws):
        rubric = Rubric(LLM("judge"), {"clear": "A child can follow it."}, points=5, minimum_total=3)
        work = await Agent("writer").work(ws, "Improve page.md.", writes=writes, until=[rubric])
        return work.report.as_json()["results"][0]["reasons"]

    world.agent("writer", lambda reply: "Done.")
    world.llm("judge", [{"clear": score(n, ("page.md", "Rain"), why=f"Worth {n}.")} for n in (2, 4)])

    assert (await world.run_one(pipeline, PAGE)).value == {"clear": "Worth 4."}


async def test_a_changed_rubric_is_judged_again_and_the_same_one_is_not(world):
    judge, clear = LLM("judge"), {"clear": "A child can follow it."}
    rubrics = [
        Rubric(judge, clear),
        Rubric(judge, clear),
        Rubric(judge, {"clear": "A farmer can follow it."}),
        Rubric(judge, clear, instruction="Be brief."),
        Rubric(judge, clear, points=2),
        Rubric(judge, clear, minimum_each=0),
        Rubric(judge, clear, sees="page.md"),
    ]
    asked = []

    @step
    async def pipeline(ws):
        await verify(ws, [rubrics[len(asked)]])
        raise RuntimeError("the next run starts this item again")

    world.llm("judge", lambda request: {"clear": score(0)})
    for _ in rubrics:
        await world.run_one(pipeline, PAGE)
        asked.append(len(world.requests("judge")))

    assert asked == [1, 1, 2, 3, 4, 5, 6]
