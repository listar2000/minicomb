"""Steps: the private copy that lands at the end, `writes`, nesting, values, and calls that are not allowed."""

from asyncio import gather, sleep

import pytest

from minicomb import Agent, MinicombError, Reject, WorkspaceBusy, check, json_matches, step, verify


async def test_a_step_works_on_a_private_copy_that_lands_when_it_ends(world):
    seen = []

    @step
    async def pipeline(ws):
        @step
        async def rewrite(copy):
            await copy.write("new.md", "New.")
            await copy.remove("old.md")
            seen.append(await ws.files())

        await rewrite(ws)
        seen.append(await ws.files())

    item = await world.run_one(pipeline, {"old.md": "Old."})

    assert seen == [["old.md"], ["new.md"]]
    assert item.files == {"new.md": "New."}


async def test_a_step_that_raises_leaves_the_workspace_as_it_was(world):
    @step
    async def inner(ws):
        await ws.write("inner.md", "Finished.")

    @step
    async def outer(ws):
        await inner(ws)
        await ws.write("old.md", "Changed.")
        assert await ws.files() == ["inner.md", "old.md"]
        raise ValueError("a bug")

    @step
    async def pipeline(ws):
        with pytest.raises(ValueError, match="a bug"):
            await outer(ws)

    item = await world.run_one(pipeline, {"old.md": "Old."})

    assert item.status == "done", item.reason
    assert item.files == {"old.md": "Old."}, "not even the work of a finished step inside it is kept"


async def test_what_a_step_does_not_write_is_scratch_that_ends_with_it(world):
    @check
    def has_notes(ws):
        ws.read("notes.md")

    @step(writes=["page.md", "charts/**"])
    async def draft(ws):
        await ws.write("plan.md", "Short.")
        await Agent("writer").work(ws, "Take notes, then write page.md.", until=[has_notes])
        assert await ws.files() == ["facts.md", "notes.md", "page.md", "plan.md"]
        assert await ws.read("facts.md") == "Cut."

    def writer(reply):
        reply.write("notes.md", f"{reply.read('plan.md')} {reply.read('facts.md')}")
        reply.write("page.md", "Page.")
        reply.write("facts.md", "Cut.")

    world.agent("writer", writer)
    item = await world.in_step(draft, {"facts.md": "Rain is water."})

    assert item.files == {"facts.md": "Rain is water.", "page.md": "Page."}


@pytest.mark.parametrize(
    "command",
    ["mkdir charts", "mkdir scratch; echo > scratch/one.svg; ln -s scratch charts"],
    ids=["empty", "link to what does not land"],
)
async def test_a_step_that_did_not_write_what_it_promised_changes_nothing(world, command):
    @step(writes=["notes.md", "charts/"])
    async def report(ws):
        await ws.write("notes.md", "Notes.")
        await ws.run(command, writes=None)

    async def use(ws):
        with pytest.raises(Reject, match="charts"):
            await report(ws)

    item = await world.in_step(use)

    assert item.files == {}


@pytest.mark.parametrize(
    "change",
    [
        lambda ws: ws.write("facts.md", "Changed."),
        lambda ws: ws.remove("facts.md"),
        lambda ws: ws.copy("page.md", "facts.md"),
        lambda ws: ws.at("data").write("size.txt", "9"),
    ],
    ids=["write", "remove", "copy", "at"],
)
async def test_the_code_of_a_step_cannot_change_a_file_that_it_does_not_write(world, change):
    went_on = []

    @step(writes="page.md")
    async def draft(ws):
        await ws.write("page.md", "Page.")
        await change(ws)
        went_on.append(True)

    files = {"facts.md": "Rain is water.", "data/size.txt": "3"}
    item = await world.run_one(draft, files)

    assert item.status == "failed"
    assert "facts.md" in item.reason or "data/size.txt" in item.reason
    assert not went_on, "the error comes from the line that is wrong"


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
        await ws.write(name, "Done.")

    @step
    async def pipeline(ws):
        writer = Agent("writer")
        first, *others = await gather(
            slow(ws, "a"),
            slow(ws, "b"),
            slow(ws.at("part"), "c"),
            writer.work(ws, "Write."),
            writer.session(ws).say("Hello."),
            return_exceptions=True,
        )
        assert first is None
        assert [type(other) for other in others] == [WorkspaceBusy] * 4

        forks = [ws.fork(), ws.fork()]
        await gather(slow(forks[0], "c"), slow(forks[1], "d"))
        await slow(ws, "e")
        return [await fork.files() for fork in forks]

    world.agent("writer", lambda reply: "Hello.")
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    assert item.value == [["a", "c"], ["a", "d"]]
    assert sorted(item.files) == ["a", "e"]
    assert not world.replies("writer"), "the one that is refused has not begun"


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


@pytest.mark.parametrize(
    ("unsavable", "told"),
    [(lambda ws: {"rain"}, "set"), (lambda ws: ws.fork(), "workspace.*version")],
    ids=["set", "workspace"],
)
@pytest.mark.parametrize("where", ["argument", "value"])
async def test_a_type_that_cannot_be_saved_is_an_error_that_names_it(world, where, unsavable, told):
    @step
    async def count(ws, words=None):
        return unsavable(ws) if where == "value" else None

    async def use(ws):
        with pytest.raises(TypeError, match=told):
            await count(ws, **({"words": unsavable(ws)} if where == "argument" else {}))

    await world.in_step(use)


@step
async def write(ws):
    await ws.write("page.md", "New.")


@pytest.mark.parametrize(
    "forget",
    [
        lambda ws: "yes" if ws.exists("page.md") else "no",
        lambda ws: list(ws.files()),
        lambda ws: ws.read("page.md") == "Page.",
        lambda ws: "Page" in ws.read("page.md"),
        lambda ws: ws.write("page.md", "New."),
        lambda ws: Agent("writer").work(ws, "Write page.md."),
        write,
        lambda ws: verify(ws, [json_matches("page.json", {})]),
    ],
    ids=["if", "for", "compare", "in", "never", "agent", "step", "verify"],
)
async def test_a_call_that_is_not_awaited_is_an_error_that_says_so(world, forget):
    @step
    async def forgetful(ws):
        forget(ws)

    @check
    async def forgetful_check(ws):
        forget(ws)

    async def use(ws):
        with pytest.raises((MinicombError, TypeError), match="await"):
            await forgetful(ws)
        with pytest.raises((MinicombError, TypeError), match="await"):  # It is no problem for an agent to repair.
            await verify(ws, [forgetful_check])

    item = await world.in_step(use, {"page.md": "Page."})

    assert item.files == {"page.md": "Page."}


async def test_a_step_called_outside_a_run_is_an_error(tmp_path):
    @step
    async def draft(ws):
        (ws / "draft.md").write_text("Draft.")

    with pytest.raises(MinicombError):
        await draft(tmp_path)
    assert not list(tmp_path.iterdir())
