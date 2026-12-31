"""What an agent `sees` and `writes`: files that it does not find, files that are put back, and calls side by side."""

import asyncio

import pytest

from minicomb import LLM, Agent, Rubric, WorkspaceBusy, check, step, verify
from tests.support.world import read_files, score


def names_in(reply) -> list[str]:
    """Everything that the agent finds in the workspace, folders too."""
    return sorted(path.relative_to(reply.folder).as_posix() for path in reply.folder.rglob("*"))


async def test_an_agent_finds_no_trace_of_what_it_does_not_see(world):
    seen = []

    @step
    async def pipeline(ws):
        solver = Agent("solver")
        await solver.work(ws, "Solve it.", sees=["task/", "!task/solution/"], writes="answer.md")
        await solver.work(ws, "Improve it.", sees="task/tests/*.sh", writes=["answer.md", "notes/**"])
        await solver.session(ws.at("task"), sees="instruction.md", writes=()).say("What is unclear?")
        await solver.work(ws, "Tidy up.")

    def solver(reply):
        seen.append(names_in(reply))
        reply.write("answer.md", "4")

    world.agent("solver", solver)
    files = {
        "task/instruction.md": "What is 2 + 2?",
        "task/solution/solve.sh": "echo 4",
        "task/tests/test.sh": "true",
        "answers/earlier.md": "It is 4.",
    }
    item = await world.run_one(pipeline, files)

    assert item.status == "done", item.reason
    assert seen == [
        ["task", "task/instruction.md", "task/tests", "task/tests/test.sh"],
        ["answer.md", "task", "task/tests", "task/tests/test.sh"],
        ["instruction.md"],
        [
            "answer.md",
            "answers",
            "answers/earlier.md",
            "task",
            "task/instruction.md",
            "task/solution",
            "task/solution/solve.sh",
            "task/tests",
            "task/tests/test.sh",
        ],
    ]
    assert item.files == {**files, "answer.md": "4"}


async def test_a_name_that_an_agent_should_see_has_to_be_there(world):
    @step
    async def pipeline(ws):
        await Agent("planner").work(ws, "Plan the trip.", sees=["trip.json", "maps/", "notes/*.md"], writes="plan.md")

    world.agent("planner", lambda reply: reply.write("plan.md", "Swim."))
    items = await world.run(pipeline, {"no-maps": {"trip.json": {}}, "maps": {"trip.json": {}, "maps/lake.svg": ""}})

    assert (items["no-maps"].status, items["maps"].status) == ("rejected", "done")
    assert "maps" in items["no-maps"].reason
    assert len(world.replies("planner")) == 1, "nothing is spent on an item that lacks its input"


async def test_an_agent_cannot_overwrite_what_it_does_not_see(world):
    async def use(ws):
        with pytest.raises(ValueError, match="writes"):
            await Agent("writer").work(ws, "Write.", sees="topic.md")
        with pytest.raises(ValueError, match="writes"):
            await Agent("writer").session(ws, sees="topic.md").say("Write.")

    world.agent("writer")
    await world.in_step(use, {"topic.md": "Rain", "draft.md": "Draft."})

    assert not world.replies("writer")


async def test_a_hidden_file_stays_when_an_agent_makes_one_of_the_same_name(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write page.md.", sees="facts/", writes="page.md")

    def writer(reply):
        reply.write("secret.md", "Mine.")
        reply.write("page.md", "Rain.")

    world.agent("writer", writer)
    files = {"facts/size.md": "9", "secret.md": "Hidden."}
    item = await world.run_one(pipeline, files)

    assert item.files == {**files, "page.md": "Rain."}, item.reason


async def test_what_an_agent_may_not_write_is_put_back_and_it_is_told(world):
    @check
    def long_enough(ws):
        if len(ws.read("page.md")) < 9:
            yield "page.md is too short"

    @step
    async def pipeline(ws):
        await Agent("writer").work(
            ws, "Write page.md.", sees=["facts/", "rules.md"], writes="page.md", until=[long_enough]
        )

    def writer(reply):
        if reply.number == 1:
            reply.write("facts/size.md", "Whatever fits.")
            (reply.folder / "rules.md").unlink()
            reply.write("draft.md", "A first try.")
            reply.write("page.md", "Rain.")
        else:
            assert read_files(reply.folder) == {
                "facts/size.md": "9",
                "rules.md": "Be brief.",
                "draft.md": "A first try.",  # What it made for itself is still there, and goes nowhere.
                "page.md": "Rain.",
            }
            reply.write("page.md", "Rain is water.")

    world.agent("writer", writer)
    files = {"facts/size.md": "9", "rules.md": "Be brief.", "secret.md": "Hidden."}
    item = await world.run_one(pipeline, files)

    assert item.files == {**files, "page.md": "Rain is water."}, item.reason
    told = world.replies("writer")[1].message
    assert all(name in told for name in ["page.md is too short", "facts/size.md", "rules.md", "draft.md"])
    assert "secret.md" not in "".join(reply.message for reply in world.replies("writer"))


async def test_calls_that_write_different_files_work_on_one_folder_at_once(world):
    all_work = asyncio.Barrier(3)

    @step(writes="summary.md")
    async def summarise(ws):
        await ws.write("summary.md", "Short.")
        await asyncio.wait_for(all_work.wait(), 5)
        assert await ws.files() == ["answers/old.txt", "summary.md", "text.md"]

    @step
    async def pipeline(ws):
        await asyncio.gather(
            Agent("one").work(ws, "Answer.", sees="text.md", writes="answers/one.txt"),
            Agent("two").work(ws, "Answer.", writes=["answers/two.txt", "answers/old.txt"]),
            summarise(ws),
            verify(ws, [Rubric(LLM("judge"), {"clear": "A child can follow it."}, sees="text.md")]),
        )

    async def reader(reply):
        reply.write(f"answers/{reply.agent}.txt", "4")
        if reply.agent == "two":
            reply.write("answers/old.txt", "5")
        await asyncio.wait_for(all_work.wait(), 5)
        others = {"one": ["answers/old.txt", "answers/two.txt"], "two": ["answers/one.txt"]}[reply.agent]
        assert not any(reply.exists(name) for name in [*others, "summary.md"])

    world.agent("one", reader)
    world.agent("two", reader)
    world.llm("judge", lambda request: {"clear": score(1, ("text.md", "Two and two."))})
    item = await world.run_one(pipeline, {"text.md": "Two and two.", "answers/old.txt": "3"})

    assert item.status == "done", item.reason
    assert item.files == {
        "text.md": "Two and two.",
        "summary.md": "Short.",
        "answers/old.txt": "5",
        "answers/one.txt": "4",
        "answers/two.txt": "4",
    }


async def test_calls_that_could_write_the_same_file_are_refused_before_they_begin(world):
    @check(writes="logs/")
    def looks_fine(ws):
        ws.write("logs/look.log", "Fine.")

    async def use(ws):
        work = Agent("writer").work
        for first, second in [
            (work(ws, "Write.", writes="page.md"), work(ws, "Write.", writes="page.md")),
            (work(ws, "Write.", writes="pages/"), work(ws.at("pages"), "Write.", writes="one.md")),
            (work(ws, "Write.", writes="*.md"), work(ws, "Write.", writes="page.*")),
            (
                work(ws, "Write.", writes="a.md", until=[looks_fine]),
                work(ws, "Write.", writes="b.md", until=[looks_fine]),
            ),
            (work(ws, "Write."), ws.run("echo > page.md", writes="page.md")),
        ]:
            before = len(world.replies("writer"))
            done, refused = await asyncio.gather(first, second, return_exceptions=True)
            assert not isinstance(done, BaseException), done
            assert isinstance(refused, WorkspaceBusy)
            assert len(world.replies("writer")) == before + 1

    def writer(reply):
        for name in ["page.md", "pages/one.md", "a.md", "b.md"]:
            reply.write(name, reply.message)

    world.agent("writer", writer)
    await world.in_step(use)
