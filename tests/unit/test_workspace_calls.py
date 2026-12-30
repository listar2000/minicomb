"""Calls on a workspace that nobody awaited, checks that cannot await, and folders that are read like a version."""

from pathlib import Path

import pytest

from minicomb import FileProblem, check, step, verify
from minicomb.workspace import kept_version
from tests.support.world import read_files, write_files


async def test_a_call_that_nobody_awaited_is_named_and_not_the_file_that_is_missing_for_it(world):
    @step
    async def pipeline(ws):
        ws.write("notes.md", "Herons wade.")
        return await ws.read("notes.md")

    item = await world.run_one(pipeline)

    assert item.status == "failed", "the content is not to blame"
    assert "`await` is missing" in item.reason
    assert "write('notes.md') at test_workspace_calls.py:" in item.reason


async def test_a_check_that_cannot_await_can_use_versions_and_forks(world):
    @check
    def compares(ws):
        before, fork = ws.version, ws.fork()
        ws.write("page.md", "new")
        fork.copy("page.md", "old.md", of=before)
        fork.copy("page.md", of=ws)
        yield f"{before.read('page.md')}, {fork.read('page.md')}, {fork.at('.').read('old.md')}"

    @step
    async def pipeline(ws):
        return (await verify(ws, [compares])).problems

    item = await world.run_one(pipeline, {"page.md": "old"})

    assert item.value == ["old, new, old"], item.reason


async def test_a_folder_of_the_record_shows_nothing_outside_it_and_stays_as_it_is(tmp_path):
    write_files(tmp_path, {"secret": "secret", "kept/d/a": "A"})
    write_files(tmp_path / "kept", {"link": Path("d/a"), "out": tmp_path / "secret"})
    kept = kept_version(tmp_path / "kept")

    assert await kept.read("link") == await kept.at("d").read("a") == "A"
    for files, name in [(kept, "out"), (kept, "../secret"), (kept.at("d"), "../../secret")]:
        with pytest.raises(FileProblem):
            await files.read(name)
    copy = await kept.fetch()
    assert read_files(copy) == {"d/a": "A", "link": "A"}
    (copy / "d/a").write_text("changed")
    assert await kept.read("d/a") == "A"
