"""The line that a workspace stands on: what is collected, what lands, and who may change what."""

from pathlib import Path

import pytest

from minicomb.engine import line
from minicomb.engine.copies import Copies
from minicomb.engine.history import new_id
from minicomb.engine.secrets import Secrets
from minicomb.protocols import SandboxSpec
from tests.support.fakes import FakeSandboxProvider
from tests.support.makers import Machines, repeat
from tests.support.twice import KEY


class Counted:
    """A history that notes the name of each method that is called."""

    def __init__(self, history):
        self.history = history
        self.calls = []

    def __getattr__(self, name):
        self.calls.append(name)
        return getattr(self.history, name)


@pytest.fixture
async def start(world, tmp_path):
    """Makes a workspace with these files. Its history is `ws.line.item.history`."""
    histories = []

    async def run(ws, command):
        with line.claiming(ws, command.writes):
            mine = await line.branch(ws)
            ran = await line.run_command(mine, command)
            await line.land(mine, ws)
            return ran

    async def start(files):
        folder = tmp_path / f"record-{len(histories)}"
        maker = Machines(Copies, FakeSandboxProvider(), SandboxSpec(), own_system=False)
        history = Counted(await maker.make(folder))
        histories.append(history)
        for name, content in files.items():
            path = tmp_path / f"files-{len(histories)}" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, Path):
                path.symlink_to(content)
            else:
                path.write_text(content)
        first = await history.begin(tmp_path / f"files-{len(histories)}" if files else None, new_id())
        ws = line.main_workspace(history, first, secrets=Secrets([KEY]), repeat=repeat, run=run)
        history.calls.clear()
        return ws

    yield start
    for history in histories:
        await history.close()


async def files_of(ws):
    return {name: await ws.read(name) for name in await ws.files()}


async def in_history(ws):
    """The files of a workspace as its history has them, whatever the line believes."""
    commit = await line.commit_of(ws)
    history = ws.line.item.history
    return {file.name: file for file in await history.files(commit)}


async def test_smoke(start):
    ws = await start({"a": "1", "d/b": "2"})
    await ws.write("c", "3")
    await ws.copy("d", "e")
    await ws.remove("a")
    assert await files_of(ws) == {"c": "3", "d/b": "2", "e/b": "2"}
    ran = await ws.run("cat c; echo -n 4 > f; echo -n 5 > g", writes="f")
    assert (ran.stdout, ran.changed, ran.left_out) == ("3", ("f",), ("g",))
    assert await files_of(ws) == {"c": "3", "d/b": "2", "e/b": "2", "f": "4"}
    print(ws.line.item.history.calls)
