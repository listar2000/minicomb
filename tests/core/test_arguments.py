"""Versions that go into a step as an argument and come out of it as a value."""

from minicomb import step


async def test_a_step_takes_versions_that_another_step_returned_also_after_a_resume(world):
    birds = ["heron", "owl"]
    calls = []

    @step
    async def sketch(ws, bird):
        calls.append("sketch")
        fork = ws.fork()
        await fork.write("page.md", f"The {bird}.")
        return fork.version

    @step
    async def choose(ws, sketches):
        calls.append("choose")
        await ws.copy("page.md", of=sketches[-1])
        return [await each.read("page.md") for each in sketches]

    @step
    async def pipeline(ws):
        read = await choose(ws, [await sketch(ws, bird) for bird in birds])
        if len(calls) < 5:
            raise RuntimeError("a bug late in the pipeline")
        return read

    await world.run_one(pipeline)
    await world.run_one(pipeline)
    assert calls == ["sketch", "sketch", "choose"], "the second run gave the saved sketches to the saved choice"

    birds[-1] = "kestrel"
    item = await world.run_one(pipeline)
    assert calls[3:] == ["sketch", "choose"], "the files in a version count, whatever its name"
    assert item.value == ["The heron.", "The kestrel."], item.reason
    assert item.files == {"page.md": "The kestrel."}
