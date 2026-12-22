"""A run that is killed at any moment, and the next one, which goes on from there."""

import asyncio
import itertools
import os
import sys
import tempfile

import pytest

from minicomb import step
from minicomb.engine.context import Start, save_start, saved_call
from minicomb.engine.record import open_record
from tests.support.world import KEY, World

WRITES = {"open", "os.mkdir", "os.remove", "os.rename", "os.rmdir", "os.symlink", "shutil.rmtree"}


def pipeline_in(world):
    """Two equal loops of two attempts, and a step that is saved whole. `work.log` in the world's folder gets a line
    for each attempt and for the step."""
    log = world.folder / "work.log"

    def work(name):
        with log.open("a") as lines:
            lines.write(f"{name}\n")
        return len(log.read_text().splitlines())

    @step
    async def draft(ws):
        async def loop(start):
            files = (start.files if start else ws).fork()
            for attempt in range(start.attempts if start else 0, 2):
                number = work("attempt")
                files.write("draft.md", f"by {number}" if attempt == 0 else files.read("draft.md") + ", twice")
                await save_start(Start(files, attempt + 1))
            ws.adopt(files)

        await saved_call("writer.work", ws, {}, loop)

    @step
    async def publish(ws):
        work("publish")
        ws.write("page.md", f"The key is {KEY}.")
        ws.remove("draft.md")

    @step
    async def pipeline(ws):
        forks = [ws.fork() for _ in range(2)]
        for fork in forks:
            await draft(fork)
        ws.adopt(forks[1])
        await publish(ws)
        return [fork.read("draft.md") for fork in forks]

    return pipeline


def killed(world, moment):
    """Run the pipeline in a process that dies when it writes to the record for the `moment`-th time. Return whether it
    got that far."""
    if child := os.fork():
        return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 9
    writes = itertools.count(1)

    def watch(event, arguments):
        in_record = event in WRITES and any(str(world.out) in str(argument) for argument in arguments[:2])
        if in_record and next(writes) == moment:
            os._exit(9)

    sys.addaudithook(watch)
    try:
        asyncio.run(world.run_one(pipeline_in(world)))
    finally:
        os._exit(0)


@pytest.mark.filterwarnings("ignore:This process .* is multi-threaded:DeprecationWarning")
def test_a_run_that_is_killed_at_any_moment_goes_on_from_there(world, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(world.folder))  # A killed run leaves its private copies there.
    for moment in itertools.count(1):
        world = World(world.folder.parent / f"killed at {moment}")
        world.folder.mkdir()
        if not killed(world, moment):
            break
        assert not [path for path in world.out.rglob("*") if path.is_file() and KEY.encode() in path.read_bytes()]

        item = asyncio.run(world.run_one(pipeline_in(world)))

        assert item.files == {"page.md": "The key is [secret]."}
        assert len({*item.value}) == 2 and all(draft.endswith(", twice") for draft in item.value), (moment, item)
        calls = [call.name for call in open_record(world.out).item("item").calls]
        assert calls == ["writer.work", "writer.work", "publish"]
        done = (world.folder / "work.log").read_text().splitlines()
        assert len(done) <= 5 + 1, (moment, done, "only the work that was interrupted is done again")
        assert not [*world.out.rglob(".*")], "nothing unfinished is left"
    assert moment > 50
