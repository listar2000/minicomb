"""What the core suite does not say about `open_sandbox`: retries, builds, and being cancelled while it stops one."""

import asyncio
from dataclasses import replace

import pytest

from minicomb import Reject, TransientError, check, open_sandbox, step, verify
from minicomb.settings import SandboxSettings
from tests.support.fakes import FakeSandbox
from tests.support.world import World, write_files


def once(function):
    """`function`, which first fails once as if the connection was lost."""
    errors = [TransientError("the connection was lost")]

    async def flaky(*arguments):
        if errors:
            raise errors.pop()
        await function(*arguments)

    return flaky


async def test_an_upload_and_a_download_are_retried_but_a_command_is_not(world, monkeypatch):
    @step
    async def pipeline(ws):
        async with open_sandbox() as sandbox:
            await sandbox.upload(ws.path, "/birds")
            await sandbox.exec("cp /birds/wren.md /birds/copy.md")
            await sandbox.download("/birds", ws.path)
            world.command_errors.append(TransientError("the command was lost"))
            await sandbox.exec("true")

    for name in ["upload", "download"]:
        monkeypatch.setattr(FakeSandbox, name, once(getattr(FakeSandbox, name)))
    item = await world.run_one(pipeline, {"wren.md": "Small."})

    assert item.status == "failed"
    assert "the command was lost" in item.reason
    assert (len(world.sandboxes), world.open_sandboxes) == (1, 0)


@pytest.fixture
def stopping(monkeypatch):
    """Stopping a sandbox takes a moment. This is set when it starts."""
    started = asyncio.Event()
    stop = FakeSandbox.stop

    async def slow_stop(sandbox):
        started.set()
        await asyncio.sleep(0.05)
        await stop(sandbox)

    monkeypatch.setattr(FakeSandbox, "stop", slow_stop)
    return started


async def use_a_sandbox():
    async with open_sandbox():
        pass


async def test_a_sandbox_is_stopped_even_when_cancelled_twice_meanwhile(world, stopping):
    @step
    async def pipeline(ws):
        using = asyncio.create_task(use_a_sandbox())
        await stopping.wait()
        for _ in range(2):
            using.cancel()
            await asyncio.sleep(0.01)
        await asyncio.wait([using])
        return [using.cancelled(), world.open_sandboxes]

    assert (await world.run_one(pipeline)).value == [True, 0]


async def test_a_sandbox_is_stopped_even_when_an_error_ends_the_step_meanwhile(world, stopping):
    async def refuse():
        await stopping.wait()
        raise Reject("there is no such bird")

    @step
    async def pipeline(ws):
        await asyncio.gather(use_a_sandbox(), refuse())

    assert (await world.run_one(pipeline)).status == "rejected"
    assert (len(world.sandboxes), world.open_sandboxes) == (1, 0)


async def test_a_sandbox_that_does_not_stop_in_time_is_stopped_again(world, monkeypatch):
    stops = []
    stop = FakeSandbox.stop

    async def hangs_once(sandbox):
        stops.append(sandbox)
        if len(stops) == 1:
            await asyncio.Event().wait()
        await stop(sandbox)

    @step
    async def pipeline(ws):
        await use_a_sandbox()

    monkeypatch.setattr("minicomb.sandbox.STOP_LIMIT_S", 0.05, raising=False)
    monkeypatch.setattr(FakeSandbox, "stop", hangs_once)
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    assert (len(stops), world.open_sandboxes) == (2, 0)


async def test_a_build_in_the_settings_is_not_the_agents_to_repair(world, monkeypatch):
    @check
    async def builds(ws):
        async with open_sandbox(image="web" if ws.exists("own image") else None):
            pass

    @step
    async def pipeline(ws):
        await verify(ws, [builds])

    write_files(world.folder / "image", {"Dockerfile": "COPY nowhere /site"})
    table = SandboxSettings(use="tests.support.fakes:FakeSandboxProvider", build=world.folder / "image")
    settings = replace(world.settings, sandboxes={"default": table})
    monkeypatch.setattr(World, "settings", settings)
    items = await world.run(pipeline, {"build": {}, "image": {"own image": ""}})

    assert items["build"].status == "failed"
    assert "sandbox.default" in items["build"].reason and "COPY nowhere" in items["build"].reason
    assert items["image"].status == "done", items["image"].reason
    assert (world.sandboxes[0].spec.image, world.sandboxes[0].spec.build) == ("web", None)


async def test_a_forgotten_dockerfile_is_a_problem_for_the_agent(world):
    @check
    async def builds(ws):
        async with open_sandbox(build=ws.at("site")):
            pass

    @step
    async def pipeline(ws):
        return (await verify(ws, [builds])).problems

    item = await world.run_one(pipeline, {"site/index.html": ""})

    (problem,) = item.value
    assert "Dockerfile" in problem
