"""What the core suite does not say about `open_sandbox`: retries, builds, and being cancelled while it stops one."""

import asyncio
from dataclasses import replace

import pytest

from minicomb import Reject, TransientError, check, open_sandbox, step, verify
from minicomb.engine.record import open_record
from minicomb.engine.runner import run_pipeline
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


async def test_an_upload_and_a_download_are_retried_but_a_command_is_not(world, monkeypatch, tmp_path):
    @step
    async def pipeline(ws):
        async with open_sandbox() as sandbox:
            await sandbox.upload(await ws.fetch(), "/birds")
            await sandbox.exec("cp /birds/wren.md /birds/copy.md")
            await sandbox.download("/birds", tmp_path / "copy")
            world.command_errors.append(TransientError("the command was lost"))
            await sandbox.exec("true")

    for name in ["upload", "download"]:
        monkeypatch.setattr(FakeSandbox, name, once(getattr(FakeSandbox, name)))
    item = await world.run_one(pipeline, {"wren.md": "Small."})

    assert item.status == "failed"
    assert "the command was lost" in item.reason
    assert (len(world.sandboxes), world.open_sandboxes) == (1, 0)


async def test_a_sandbox_of_the_pipeline_is_in_the_record_while_it_runs(world):
    """So that the next run stops it, if this one is killed."""

    def running():
        return open_record(world.out).state().machines.get("item", {})

    @step
    async def pipeline(ws):
        async with open_sandbox("big") as sandbox:
            return running().keys() == {sandbox.id} and running()[sandbox.id]._asdict()

    use = "tests.support.fakes:FakeSandboxProvider"
    big = SandboxSettings("big", use=use)
    settings = replace(world.settings, sandboxes={**world.settings.sandboxes, "big": big})
    state = await run_pipeline(pipeline, None, world.out, settings)

    assert state.items["item"].ended["value"] == {"use": use, "options": {}}, state.items["item"].reason
    assert running() == {}


async def test_a_command_in_a_sandbox_of_the_pipeline_has_a_limit(world):
    @step
    async def pipeline(ws):
        async with open_sandbox() as sandbox:
            return (await sandbox.exec("sleep 5", timeout_s=0.1)).exit_code

    assert (await world.run_one(pipeline)).value == 124


class Stops:
    """What happens when a sandbox is stopped. Each stop takes a moment, and the first ones may go wrong."""

    def __init__(self, stop):
        self.started = asyncio.Event()
        self.failing = 0
        self.hanging = 0
        self._stop = stop

    async def __call__(self, sandbox):
        self.started.set()
        await asyncio.sleep(0.02)
        if self.hanging:
            self.hanging -= 1
            await asyncio.Event().wait()
        if self.failing:
            self.failing -= 1
            raise TransientError("the platform is busy")
        await self._stop(sandbox)


@pytest.fixture
def stops(monkeypatch):
    stops = Stops(FakeSandbox.stop)
    monkeypatch.setattr(FakeSandbox, "stop", lambda sandbox: stops(sandbox))
    monkeypatch.setattr("minicomb.pipeline.sandbox.STOP_LIMIT_S", 0.5)
    return stops


async def use_a_sandbox():
    async with open_sandbox():
        pass


@pytest.mark.parametrize("trouble", [{"failing": 2}, {"hanging": 1}])
async def test_stopping_a_sandbox_is_tried_again(world, stops, trouble):
    @step
    async def pipeline(ws):
        await use_a_sandbox()

    vars(stops).update(trouble)
    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason
    assert (len(world.sandboxes), world.open_sandboxes) == (1, 0)


@pytest.mark.parametrize(
    ("trouble", "wait_s"),
    [({}, 0), ({"failing": 1}, 0), ({"hanging": 1}, 0), ({"failing": 1}, 0.05)],
    ids=["works", "fails", "hangs", "waits to try again"],
)
async def test_a_sandbox_is_stopped_even_when_cancelled_meanwhile(world, stops, trouble, wait_s):
    @step
    async def pipeline(ws):
        using = asyncio.create_task(use_a_sandbox())
        await stops.started.wait()
        await asyncio.sleep(wait_s)
        for _ in range(2):
            using.cancel()
            await asyncio.sleep(0.005)
        await asyncio.wait([using])
        return [using.cancelled(), world.open_sandboxes]

    vars(stops).update(trouble)
    world.limits["retry_wait_s"] = wait_s * 2
    item = await world.run_one(pipeline)

    assert item.value == [True, 0], item.reason
    assert open_record(world.out).state().machines == {}


async def test_a_check_that_was_cancelled_does_not_run_again_when_its_sandbox_cannot_be_stopped(world, stops):
    @check
    async def builds(ws):
        await use_a_sandbox()

    @step
    async def pipeline(ws):
        checking = asyncio.create_task(verify(ws, [builds]))
        await stops.started.wait()
        checking.cancel()
        await asyncio.wait([checking])
        return checking.cancelled()

    stops.failing = 100
    item = await world.run_one(pipeline)

    assert item.value is True, item.reason
    assert len(world.sandboxes) == 1


async def test_a_sandbox_is_stopped_even_when_an_error_ends_the_step_meanwhile(world, stops):
    async def refuse():
        await stops.started.wait()
        raise Reject("there is no such bird")

    @step
    async def pipeline(ws):
        await asyncio.gather(use_a_sandbox(), refuse())

    assert (await world.run_one(pipeline)).status == "rejected"
    assert (len(world.sandboxes), world.open_sandboxes) == (1, 0)


async def test_a_build_in_the_settings_is_not_the_agents_to_repair(world, monkeypatch):
    @check
    async def builds(ws):
        async with open_sandbox(image="web" if await ws.exists("own image") else None):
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
