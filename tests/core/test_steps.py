"""Steps: the private copy, `needs` and `makes`, nesting, values, and calls that are not allowed."""

from asyncio import gather, sleep

import pytest

from minicomb import Agent, MinicombError, Reject, Workspace, WorkspaceBusy, check, step


async def test_a_step_works_on_a_private_copy_that_replaces_the_workspace_when_it_ends(world):
    seen = []

    @step
    async def pipeline(ws):
        @step
        async def rewrite(copy):
            copy.write("new.md", "New.")
            copy.remove("old.md")
            seen.append(ws.files())

        await rewrite(ws)
        seen.append(ws.files())

    item = await world.run_one(pipeline, {"old.md": "Old."})

    assert seen == [["old.md"], ["new.md"]]
    assert item.files == {"new.md": "New."}


async def test_a_step_that_raises_leaves_the_workspace_as_it_was(world):
    @step
    async def inner(ws):
        ws.write("inner.md", "Finished.")

    @step
    async def outer(ws):
        await inner(ws)
        ws.write("old.md", "Changed.")
        assert ws.files() == ["inner.md", "old.md"]
        raise ValueError("a bug")

    @step
    async def pipeline(ws):
        with pytest.raises(ValueError, match="a bug"):
            await outer(ws)

    item = await world.run_one(pipeline, {"old.md": "Old."})

    assert item.status == "done", item.reason
    assert item.files == {"old.md": "Old."}, "not even the work of a finished step inside it is kept"


async def test_a_step_does_not_start_without_what_it_needs(world):
    started = []

    @step(needs=["input.json", "data/"])
    async def research(ws):
        started.append(True)

    item = await world.run_one(research, {"input.json": {}})

    assert item.status == "rejected"
    assert "data/" in item.reason
    assert not started


async def test_a_step_that_did_not_make_what_it_promised_changes_nothing(world):
    @step(makes=["notes.md", "charts/*.svg"])
    async def report(ws):
        ws.write("notes.md", "Notes.")

    @step
    async def pipeline(ws):
        with pytest.raises(Reject, match=r"charts/\*\.svg"):
            await report(ws)

    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    assert item.files == {}


async def test_a_step_takes_arguments_and_returns_a_value(world):
    @check
    def rule(ws):
        return []

    @step
    async def measure(ws, unit, scale=1, *, by, rule):
        return {"size": f"{3 * scale} {unit}", "by": type(by).__name__, "rule": rule.name}

    @step
    async def pipeline(ws, scale=2):
        return await measure(ws, "cm", scale=scale, by=Agent("measurer"), rule=rule)

    item = await world.run_one(pipeline)

    assert item.value == {"size": "6 cm", "by": "Agent", "rule": "rule"}


async def test_two_calls_cannot_change_one_workspace_at_the_same_time(world):
    @step
    async def slow(ws, name):
        await sleep(0.05)
        ws.write(name, "Done.")

    @step
    async def pipeline(ws):
        writer = Agent("writer")
        first, *others = await gather(
            slow(ws, "a"),
            slow(ws, "b"),
            slow(ws.at("part"), "c"),
            writer.work(ws, "Write."),
            writer.chat(ws).say("Hello."),
            return_exceptions=True,
        )
        assert first is None
        assert [type(other) for other in others] == [WorkspaceBusy] * 4

        forks = [ws.fork(), ws.fork()]
        await gather(slow(forks[0], "c"), slow(forks[1], "d"))
        await slow(ws, "e")
        return [fork.files() for fork in forks]

    world.agent("writer", lambda turn: "Hello.")
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    assert item.value == [["a", "c"], ["a", "d"]]
    assert sorted(item.files) == ["a", "e"]


async def test_calls_still_running_when_a_step_ends_are_cancelled(world):
    finished = []

    @step
    async def draft(ws, wait):
        await sleep(wait)
        if not wait:
            raise Reject("this topic is taken")
        finished.append(wait)

    @step
    async def drafts(ws):
        await gather(draft(ws.fork(), 0.1), draft(ws.fork(), 0))

    @step
    async def pipeline(ws):
        with pytest.raises(Reject, match="this topic is taken"):
            await drafts(ws)
        await sleep(0.2)
        return "went on"

    item = await world.run_one(pipeline)

    assert item.value == "went on", item.reason
    assert finished == [], "`gather` alone lets the other draft go on, and spend"


@pytest.mark.parametrize("where", ["argument", "value"])
async def test_a_type_that_cannot_be_saved_is_an_error_that_names_it(world, where):
    @step
    async def count(ws, words=None):
        return {"rain"} if where == "value" else None

    @step
    async def pipeline(ws):
        with pytest.raises(TypeError, match="set"):
            await count(ws, **({"words": {"rain"}} if where == "argument" else {}))
        return "caught"

    assert (await world.run_one(pipeline)).value == "caught"


async def test_a_step_called_outside_a_run_is_an_error(tmp_path):
    @step
    async def draft(ws):
        ws.write("draft.md", "Draft.")

    with pytest.raises(MinicombError):
        await draft(Workspace(tmp_path))
    assert not list(tmp_path.iterdir())
