"""Bringing back the files of a version that are only in a save at the sandbox provider. That this works is for the core
suite, which does it on real layers too. Here is what can be wrong with a save, and what happens to the sandbox."""

import asyncio
import json
import os
import signal
import time
from functools import partial
from pathlib import Path

import pytest

from minicomb import Agent, MinicombError, step
from minicomb.cli import main
from minicomb.engine.fetch import fetch
from minicomb.engine.home import History
from minicomb.engine.layers import Layers
from minicomb.engine.record import Record, open_record
from minicomb.errors import SaveGone
from tests.support import fakes, this_machine
from tests.support.machine import FakeMachine, history_for
from tests.support.world import read_files

USE = "tests.support.fakes:FakeSandboxProvider"
TOMORROW = time.time() + 86_400
DAY = time.strftime("%Y-%m-%d", time.localtime(TOMORROW))


@step
async def one_page(ws):
    await Agent("writer").work(ws, "Write page.md.")


@pytest.fixture
def record(world, monkeypatch, tmp_path) -> Record:
    """Of a run whose item has the contents of its files at the provider only."""
    monkeypatch.setattr("minicomb.engine.item.history_for", history_for)
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.chdir(tmp_path)
    world.history = "machine"
    world.agent("writer", lambda turn: turn.write("page.md", "Rain."))
    asyncio.run(world.run_one(one_page))
    assert not [*(world.out / "items/item/history/data").iterdir()]
    note_save(open_record(world.out), until=TOMORROW)
    return open_record(world.out)


def note_save(record: Record, **change: object) -> None:
    path = record.path / "items/item/machine.json"
    told = json.loads(path.read_text())
    told["save"] = told["save"] | change if change else None
    path.write_text(json.dumps(told))


def file_of_save(record: Record) -> Path:
    told = json.loads((record.path / "items/item/machine.json").read_text())
    return fakes.current.folder / "saves" / told["save"]["id"]


async def test_a_version_that_nobody_has_any_more_is_told_with_the_reason(record, monkeypatch, tmp_path):
    version = record.versions("item")[-1].id
    save = file_of_save(record)
    for commits, change, problem in (
        ("[]", {"until": TOMORROW}, f"the last save of item does not have version {version[:7]}"),
        (None, {"until": TOMORROW}, f"{USE} was to keep them until {DAY}, and does not have them any more"),
        ("[]", {"until": 86_400 * 365.5}, f"{USE} kept them until 1971-01-01, so version {version[:7]} cannot"),
        ("[]", {}, f"version {version[:7]} were lost with the machine of item, before its first save"),
    ):
        save.write_text(commits) if commits else save.unlink()
        note_save(record, **change)
        with pytest.raises(MinicombError) as error:
            await fetch(record, "item", version, tmp_path / "files")
        assert problem in str(error.value)
    assert not (tmp_path / "files").exists()


async def test_a_save_that_a_run_replaces_at_that_moment_is_not_the_last_word(record, monkeypatch, tmp_path):
    save = file_of_save(record)
    save.rename(save.with_name("newer"))
    holds = FakeMachine.holds

    async def replaced(self):
        try:
            return await holds(self)
        except SaveGone:
            note_save(record, id="newer")
            raise

    monkeypatch.setattr(FakeMachine, "holds", replaced)
    await fetch(record, "item", record.versions("item")[-1].id, tmp_path / "files")
    assert read_files(tmp_path / "files") == {"page.md": "Rain."}


class Slow:
    """A sandbox whose first command takes long, so somebody presses Ctrl-C, and once more while it stops."""

    def __init__(self, id: str) -> None:
        self.id = id
        self.stops = 0

    async def exec(self, command, **options):
        os.kill(os.getpid(), signal.SIGINT)
        await asyncio.sleep(10)

    async def stop(self):
        os.kill(os.getpid(), signal.SIGINT)
        await asyncio.sleep(0.05)
        self.stops += 1


def test_ctrl_c_stops_the_sandbox_that_was_started(record, monkeypatch, capsys):
    started = []

    async def create(self, spec):
        started.append(Slow(f"sandbox-{len(started)}"))
        return started[-1]

    monkeypatch.setattr(fakes.FakeSandboxProvider, "create", create)
    monkeypatch.setattr("minicomb.engine.item.history_for", lambda _: partial(History, Layers))
    version = record.versions("item")[-1].id[:7]
    assert main(["fetch", str(record.path), "item", version, "--to", "files"]) == 1
    assert [sandbox.stops for sandbox in started] == [1]
    assert capsys.readouterr().out == ""


def test_a_sandbox_that_cannot_be_stopped_is_named(record, monkeypatch, capsys):
    holds = FakeMachine.holds

    async def leaves_one(self):
        self.on_machine("sb-7", True)
        return await holds(self)

    monkeypatch.setattr(FakeMachine, "holds", leaves_one)
    version = record.versions("item")[-1].id[:7]
    assert main(["fetch", str(record.path), "item", version, "--to", "files"]) == 0
    told = capsys.readouterr()
    assert told.out == "The files of item are in files/\n"
    assert "sb-7 could not be stopped; it stops by itself within an hour" in told.err


def test_a_command_that_lacks_something_says_how_to_write_it(record, capsys):
    out, version = str(record.path), record.versions("item")[-1].id[:7]
    for command, problem in (
        (["item", version], "Missing option '--to'"),
        (["item", "f00", "--to", "files"], 'item has no version "f00"; there are'),
        (["itme", version, "--to", "files"], 'has no item "itme"'),
    ):
        assert main(["fetch", out, *command]) == 2
        assert problem in capsys.readouterr().err


@pytest.mark.skipif(not this_machine.is_ready(), reason="needs a machine that may be lost")
async def test_what_was_lost_with_a_machine_is_told_apart_from_what_a_save_has(world, monkeypatch, tmp_path):
    @step
    async def pipeline(ws):
        await Agent("scout").work(ws, "Write facts.md.")
        await Agent("writer").work(ws, "Write page.md.")

    def writer(turn):
        if len(world.turns("writer")) == 1:
            world.lose_machines()
        turn.write("page.md", "Rain.")

    save = this_machine.OneFolder.save

    async def save_later(self, *given):
        await world.may_save.wait()
        return await save(self, *given)

    monkeypatch.setattr(this_machine.OneFolder, "save", save_later)
    world.history = "layers"
    world.may_save.clear()
    world.agent("scout", lambda turn: turn.write("facts.md", f"Facts {len(world.turns('scout'))}."))
    world.agent("writer", writer)
    await world.run_one(pipeline)
    record = open_record(world.out)
    lost, again, page = [version for version in record.versions("item") if version.by == "turn"]

    with pytest.raises(MinicombError, match="it was lost with the machine that held it"):
        await fetch(record, "item", lost.id, tmp_path / "lost")
    for version, files in ((again, {"facts.md": "Facts 2."}), (page, {"facts.md": "Facts 2.", "page.md": "Rain."})):
        await fetch(record, "item", version.id, tmp_path / version.id)
        assert read_files(tmp_path / version.id) == files
