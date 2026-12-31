"""Copying out of a record while others are at work: every folder is whole or not there, and nobody's files change."""

import asyncio
import json
from pathlib import Path

import pytest

from minicomb import step
from minicomb.engine import export as module
from minicomb.engine.events import RunState
from minicomb.engine.export import export
from minicomb.engine.record import RecordWriter, open_record
from minicomb.engine.secrets import Secrets
from minicomb.errors import MinicombError, SettingsError
from tests.support.world import read_files, write_files

ALL = {"a/page.md": "Rain.", "b/page.md": "Rain."}


@step
async def pipeline(ws):
    await ws.write("page.md", "Rain.")


@pytest.fixture
def during_the_copy(monkeypatch):
    """Do something when the folder of an item is about to be copied."""

    def during(id, act) -> None:
        def copy_folder(source: Path, target: Path) -> None:
            if target.name == id:
                act()
            copy(source, target)

        monkeypatch.setattr(module, "copy_folder", copy_folder)

    copy = module.copy_folder
    return during


def test_two_exports_at_once_do_not_mix_their_files(world, tmp_path, during_the_copy):
    asyncio.run(world.run(pipeline, {"a": {}, "b": {}}))
    record, to = open_record(world.out), tmp_path / "out"
    during_the_copy("a", lambda: write_files(to, {"b/page.md": "Of another run."}))

    with pytest.raises(SettingsError, match="out/b is there already"):
        asyncio.run(export(record, to))
    assert [path.name for path in to.iterdir()] == ["b"], "neither `a` nor what was unfinished"
    assert read_files(to) == {"b/page.md": "Of another run."}


@pytest.mark.parametrize("error", [OSError, asyncio.CancelledError])
async def test_an_export_that_breaks_off_leaves_nothing_so_it_can_be_repeated(world, tmp_path, during_the_copy, error):
    loop = asyncio.get_running_loop()

    def break_off() -> None:
        if error is OSError:
            raise OSError("No space left on device")
        loop.call_soon_threadsafe(exporting.cancel)

    await world.run(pipeline, {"a": {}, "b": {}})
    record, to = open_record(world.out), tmp_path / "out"
    during_the_copy("b", break_off)
    exporting = asyncio.create_task(export(record, to))
    with pytest.raises(error):
        await exporting
    assert not to.exists()

    during_the_copy("b", lambda: None)
    await export(record, to)
    assert read_files(to) == ALL


async def test_no_command_changes_an_item_while_it_is_copied_and_one_that_a_command_has_is_left_out(
    world, tmp_path, during_the_copy
):
    await world.run(pipeline, {"a": {}, "b": {}})
    record, other = open_record(world.out), RecordWriter(world.out, Secrets([]), RunState())
    taken = []
    during_the_copy("a", lambda: taken.append(other.item("a").take()))
    assert other.item("b").take()

    done = await export(record, tmp_path / "out")

    write_files(tmp_path / "again", {"b/page.md": "Of last time."})
    await export(record, tmp_path / "again")

    assert taken == [False, False]
    assert read_files(tmp_path / "again") == {"a/page.md": "Rain.", "b/page.md": "Of last time."}
    assert (read_files(tmp_path / "out"), done.without) == ({"a/page.md": "Rain."}, {"running": 1})
    assert other.item("a").take(), "it is free again"
    other.close()


async def test_a_folder_that_another_program_fills_at_the_last_moment_stays_and_no_empty_one_is_left(
    world, tmp_path, monkeypatch
):
    def rename(source: Path, target: Path) -> Path:
        if target == to / "b":
            (target / "other.md").write_text("Not ours.")
        return move(source, target)

    move, to = Path.rename, tmp_path / "out"
    await world.run(pipeline, {"a": {}, "b": {}, "c": {}})
    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(OSError, match="not empty"):
        await export(open_record(world.out), to)
    assert read_files(to) == {"a/page.md": "Rain.", "b/other.md": "Not ours."}
    assert sorted(path.name for path in to.iterdir()) == ["a", "b"]


def test_a_place_that_is_taken_at_the_last_moment_is_named_and_no_empty_folder_is_left(world, tmp_path, monkeypatch):
    def mkdir(place: Path, *about, **more) -> None:
        if place == to / "c" and not more:
            write_files(to, {"a/other.md": "Not ours.", "c/other.md": "Not ours."})
        make(place, *about, **more)

    make, to = Path.mkdir, tmp_path / "out"
    asyncio.run(world.run(pipeline, {"a": {}, "b": {}, "c": {}}))
    monkeypatch.setattr(Path, "mkdir", mkdir)
    with pytest.raises(SettingsError, match="out/c is there already"):
        asyncio.run(export(open_record(world.out), to))
    assert sorted(path.name for path in to.iterdir()) == ["a", "c"]


async def test_nothing_from_outside_an_item_is_copied_and_nothing_goes_elsewhere(world, tmp_path):
    await world.run(pipeline, {"a": {}})
    record, to = open_record(world.out), tmp_path / "out"
    with pytest.raises(SettingsError, match="a version goes with an item"):
        await export(record, to, version="3f")

    output = record.folders("a")["output"]
    output.rename(tmp_path / "elsewhere")
    output.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(MinicombError, match="the output of a is gone"):
        await export(record, to)

    told = record.folder("a") / "item.json"
    told.write_text(json.dumps(json.loads(told.read_text()) | {"output": "../neighbour"}))
    with pytest.raises(MinicombError, match="not that of one folder"):
        await export(record, to)
    assert not (tmp_path / "neighbour").exists()
