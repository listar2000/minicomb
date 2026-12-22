"""What the core suite does not say about checks: errors in a group, evidence between entries, and unusual checks."""

import asyncio
import functools

import pytest

from minicomb import (
    CheckResult,
    Reject,
    TransientError,
    Workspace,
    WorkspaceBusy,
    check,
    open_sandbox,
    step,
    unchanged,
    verify,
)
from tests.support.world import write_files


async def test_an_error_in_one_check_of_a_group_stops_the_others(world):
    opened = asyncio.Event()

    @check
    async def builds(ws):
        async with open_sandbox():
            opened.set()
            await asyncio.Event().wait()

    @check
    async def possible(ws):
        await opened.wait()
        raise Reject("there is no such bird")

    @step
    async def pipeline(ws):
        await verify(ws, [(builds, possible)])

    item = await world.run_one(pipeline)

    assert (item.status, item.reason) == ("rejected", "there is no such bird")
    assert (len(world.sandboxes), world.open_sandboxes) == (1, 0)


async def test_later_entries_see_evidence_but_a_rejection_leaves_none(world):
    @check(keeps="logs/")
    def counted(ws):
        ws.remove("logs/old.log")
        ws.write("logs/new.log", "Three birds.")

    @check
    def possible(ws):
        if ws.exists("hopeless"):
            raise Reject(", ".join(ws.files("logs/")))

    @step
    async def pipeline(ws):
        try:
            await verify(ws, [counted, possible])
        except Reject as rejection:
            assert rejection.reason == "logs/new.log"
        return ws.files("logs/")

    items = await world.run(pipeline, {"fine": {"logs/old.log": ""}, "gives-up": {"logs/old.log": "", "hopeless": ""}})

    assert items["fine"].value == ["logs/new.log"], items["fine"].reason
    assert items["gives-up"].value == ["logs/old.log"], items["gives-up"].reason


async def test_a_check_can_run_others_whose_evidence_stays_with_it(world):
    @check(keeps="logs/")
    def counted(ws):
        ws.write("logs/count.log", "Two birds.")
        yield "there are too few birds"

    @check
    async def complete(ws):
        report = await verify(ws, [counted.at("list")])
        for problem in report.problems:
            yield problem
        yield ws.read("list/logs/count.log")

    @step
    async def pipeline(ws):
        return (await verify(ws, [complete.at("guide")])).problems

    item = await world.run_one(pipeline, {"guide/list/birds.md": ""})

    assert item.value == ["guide: list: there are too few birds", "guide: Two birds."], item.reason
    assert list(item.files) == ["guide/list/birds.md"]


async def test_a_step_cannot_change_a_workspace_that_is_being_checked(world):
    @check
    async def slow(ws):
        await asyncio.Event().wait()

    @step
    async def draft(ws):
        ws.write("draft.md", "Lost?")

    @step
    async def pipeline(ws):
        with pytest.raises(WorkspaceBusy):
            await asyncio.gather(verify(ws, [slow]), draft(ws))

    item = await world.run_one(pipeline)

    assert item.status == "done", item.reason


async def test_the_copies_of_checks_do_not_pile_up(world):
    copies = []

    @check(keeps="logs/")
    def counted(ws):
        copies.append(ws.path)
        copies.append(ws.fork().path)
        ws.write("logs/count.log", "Three birds.")
        if len(copies) == 2:
            raise TransientError("the connection was lost")

    @step
    async def pipeline(ws):
        await verify(ws, [counted])
        return [path.exists() for path in copies]

    item = await world.run_one(pipeline)

    assert item.value == [False] * 4, item.reason
    assert item.files == {"logs/count.log": "Three birds."}


async def test_a_rejection_can_carry_the_files_of_a_check(world):
    @check
    def possible(ws):
        ws.write("sketch.md", "A bird?")
        raise Reject("there is no such bird", workspace=ws)

    @step
    async def pipeline(ws):
        try:
            await verify(ws, [possible])
        except Reject as rejection:
            return rejection.workspace.read("sketch.md")

    assert (await world.run_one(pipeline)).value == "A bird?"


async def test_unchanged_notices_links_and_the_executable_bit(tmp_path):
    write_files(tmp_path, {"run.sh": "", "wren.md": "Small.", "robin.md": "Small.", "june.md": "Rain."})
    (tmp_path / "latest.md").symlink_to("june.md")
    ws = Workspace(tmp_path)
    pinned = unchanged(ws, "run.sh", "wren.md", "latest.md")
    assert (await pinned.judge(ws)).passed

    (tmp_path / "run.sh").chmod(0o755)
    (tmp_path / "wren.md").unlink()
    (tmp_path / "wren.md").symlink_to("robin.md")
    ws.write("june.md", "Sun.")

    told = (await pinned.judge(ws)).problems
    assert [problem.split()[0] for problem in told] == ["latest.md", "run.sh", "wren.md"]


class Titled:
    """A check that is not made with `check`."""

    name = "titled"
    keeps = "logs/"

    async def judge(self, ws):
        ws.write("logs/titled.log", "Looked.")
        return CheckResult(self.name, ws.read("title.txt") != "")

    def at(self, folder):
        return self


async def test_a_class_can_be_a_check_with_evidence_and_unreadable_files(world):
    @step
    async def pipeline(ws):
        return (await verify(ws, [Titled()])).problems

    item = await world.run_one(pipeline)

    (problem,) = item.value
    assert "title.txt" in problem
    assert item.files == {"logs/titled.log": "Looked."}


async def test_an_async_check_may_be_wrapped_by_a_plain_function(tmp_path):
    async def short(ws):
        return "draft.md is too long"

    @check
    @functools.wraps(short)
    def wrapped(ws):
        return short(ws)

    assert (await wrapped.judge(Workspace(tmp_path))).problems == ("draft.md is too long",)


@pytest.mark.parametrize("answer", [False, (True, "draft.md is too long")])
async def test_an_answer_that_is_not_text_is_an_error_and_not_a_problem(tmp_path, answer):
    @check
    def short(ws):
        return answer

    with pytest.raises(TypeError):
        await short.judge(Workspace(tmp_path))
