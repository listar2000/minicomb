"""Steps, runs and resuming: details that the core suite does not reach."""

import asyncio
import os
from dataclasses import dataclass

import pytest

from minicomb import FileProblem, Reject, TransientError, step
from minicomb._context import plugin, retrying, saved_call
from minicomb.errors import SettingsError
from minicomb.protocols import CompletionRequest, Message


class TooFewBirds(Reject):
    def __init__(self, seen, *, files):
        super().__init__(f"only {seen} birds", workspace=files)
        self.seen = seen


async def test_a_reused_rejection_is_caught_as_before_and_leaves_the_workspace_alone(world):
    counts = []

    @step
    async def count(ws):
        counts.append(True)
        ws.write("birds.md", "A heron.")
        raise TooFewBirds(1, files=ws.fork())

    @step(needs="map.svg")
    async def travel(ws):
        pass

    @step
    async def pipeline(ws):
        try:
            await count(ws)
        except TooFewBirds as rejection:
            told = [rejection.seen, str(rejection), rejection.workspace.read("birds.md"), ws.files()]
        with pytest.raises(FileProblem, match=r"map\.svg"):
            await travel(ws)
        if world.state.items == {}:
            raise RuntimeError("a bug in the first run")
        return told

    await world.run_one(pipeline)
    item = await world.run_one(pipeline)

    assert item.value == [1, "only 1 birds", "A heron.", []], item.reason
    assert len(counts) == 1


async def test_a_value_that_a_later_run_could_not_read_is_an_error_at_once(world):
    @dataclass
    class Sighting:
        bird: str

    @step
    async def look(ws):
        ws.write("seen.md", "A heron.")
        return Sighting("heron")

    @step
    async def pipeline(ws):
        with pytest.raises(TypeError, match="Sighting"):
            await look(ws)
        return ws.files()

    assert (await world.run_one(pipeline)).value == []


async def test_retries_around_retries_do_not_multiply(world):
    def busy(request):
        raise TransientError("the service is busy")

    @step
    async def pipeline(ws):
        async def turn():
            try:
                await plugin("endpoint").complete(CompletionRequest("clerk/1", [Message("user", "Hello.")]))
            except TransientError as error:
                raise TransientError("the turn failed") from error

        await retrying(turn)

    world.llm("clerk", busy)
    world.limits["retries"] = 2
    item = await world.run_one(pipeline)

    assert item.status == "failed"
    assert len(world.requests("clerk")) == 3


async def test_a_rejection_in_a_task_group_rejects_the_item(world):
    @step(needs="map.svg")
    async def travel(ws):
        pass

    @step
    async def pipeline(ws):
        async with asyncio.TaskGroup() as group:
            group.create_task(travel(ws))

    item = await world.run_one(pipeline)

    assert (item.status, item.reason) == ("rejected", "travel cannot start without map.svg")


async def test_a_cancelled_task_of_the_pipeline_fails_its_item_and_no_other(world):
    @step
    async def pipeline(ws):
        if ws.exists("tired.md"):
            nap = asyncio.create_task(asyncio.sleep(60))
            asyncio.get_running_loop().call_soon(nap.cancel)
            await nap

    items = await world.run(pipeline, {"heron": {"tired.md": ""}, "owl": {}})

    assert (items["heron"].status, items["owl"].status) == ("failed", "done")


async def test_the_record_follows_a_step_on_a_folder_of_the_items_files(world):
    @step
    async def translate(ws):
        ws.write("page.md", "Der Reiher.")
        ws.remove("notes.md")

    @step
    async def pipeline(ws):
        await translate(ws.at("de"))
        raise RuntimeError("a bug, so that the pipeline itself never finishes")

    item = await world.run_one(pipeline, {"page.md": "The heron.", "de/notes.md": "Reiher?"})

    assert item.files == {"page.md": "The heron.", "de/page.md": "Der Reiher."}


async def test_a_call_can_be_saved_when_its_workspace_holds_a_pipe(world):
    async def nothing(start):
        return None

    @step
    async def pipeline(ws):
        os.mkfifo(ws.path / "server.pipe")
        await saved_call("verify", ws, {}, nothing)

    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason


async def test_a_run_never_writes_into_a_folder_of_something_else(world):
    @step
    async def pipeline(ws):
        pass

    world.out.mkdir()
    (world.out / "photo.jpg").touch()

    with pytest.raises(SettingsError):
        await world.run_one(pipeline)
    assert [path.name for path in world.out.iterdir()] == ["photo.jpg"]


async def test_forks_are_deleted_when_their_call_ends_unless_its_rejection_holds_them(world):
    forks = []

    @step
    async def draft(ws):
        forks.extend(ws.fork() for _ in range(3))
        raise Reject("the third is the best", workspace=forks[-1])

    @step
    async def pipeline(ws):
        with pytest.raises(Reject):
            await draft(ws)
        return [fork.path.exists() for fork in forks]

    item = await world.run_one(pipeline)

    assert item.value == [False, False, True], item.reason
    assert not forks[-1].path.exists(), "the item has ended"
