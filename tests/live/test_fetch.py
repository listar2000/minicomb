"""The files of each version of an item, after its sandboxes are gone. The agents only do what a script says, so this
costs a few minutes of small sandboxes."""

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import pytest

from minicomb.cli import main
from minicomb.engine.record import open_record
from minicomb.protocols import SandboxProvider
from tests.support.world import write_files

pytestmark = [pytest.mark.live, pytest.mark.timeout(900)]

PIPELINE = '''
from minicomb import Agent, check, step
from minicomb.protocols import ReplyEvent

class Nobody:
    """The service that has its model. Nothing asks it anything."""

    def __init__(self, url, key):
        self.url, self.key = url, key

    async def complete(self, request, *, on_text=None):
        raise NotImplementedError

class Obeys:
    """An agent that runs `replies/1.sh` in its first reply, `replies/2.sh` in its second, and so on."""

    install = ""
    run = "echo reply >> $MEMORY/replies; bash replies/$(wc -l < $MEMORY/replies).sh"
    session = None

    async def read(self, output):
        async for line in output:
            pass
        yield ReplyEvent("done", "Done.")

@check
def has_an_end(ws):
    if "The end." not in ws.read("page.md"):
        yield "page.md has no end"

@step(input="./", writes=["page.md", "photos/**"])
async def pipe(ws):
    await ws.run("ln -s 1.raw photos/cover; printf 'echo hi' > photos/show; chmod +x photos/show", writes="photos/**")
    await Agent("writer").work(ws, "Write page.md.", until=[has_an_end], attempts=2)
'''

SETTINGS = """
[provider.nobody]
use = "follows:Nobody"
url = "http://nobody.invalid"

[agent.writer]
harness = "follows:Obeys"
model = "nobody:obeys"
"""


@pytest.mark.long
def test_the_files_of_each_version_can_be_had_when_the_sandboxes_are_gone(
    use: str, provider: SandboxProvider, tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delitem(sys.modules, "follows", raising=False)  # Each provider gets its own file of that name.
    photo = os.urandom(3_000_000)
    replies = {"replies/1.sh": "echo Rain. > page.md; rm photos/cover"}
    write_files(tmp_path / "items/heron", {**replies, "replies/2.sh": "echo The end. >> page.md"})
    write_files(tmp_path / "items/owl", {**replies, "replies/2.sh": "echo Snow. >> page.md"})
    for item in ("heron", "owl"):
        (tmp_path / "items" / item / "photos").mkdir()
        (tmp_path / "items" / item / "photos/1.raw").write_bytes(photo)
    sandbox = f'[sandbox.default]\nuse = "{use}"\nimage = "python:3.12-slim"\ncpus = 1\nlifetime_s = 900\n'
    write_files(tmp_path, {"follows.py": PIPELINE, "minicomb.toml": SETTINGS + sandbox})
    try:
        ended = main(["run", "follows.py:pipe", "items/heron", "items/owl", "--out", "june"])
        told = capsys.readouterr().out
        assert (ended, "1 of 2 done" in told, "Rejected  1" in told) == (1, True, True), told
        look_at_all_versions(photo, provider, capsys)
    finally:
        asyncio.run(leave_nothing(provider))


def look_at_all_versions(photo: bytes, provider: SandboxProvider, capsys) -> None:
    record = open_record(Path("june"))
    assert record.state().machines == {}, "all sandboxes are stopped"
    for id, last in (("heron", "Rain.\nThe end.\n"), ("owl", "Rain.\nSnow.\n")):
        main(["show", "june", id])
        page = capsys.readouterr().out
        main(["show", "june", id, "--json"])
        versions = json.loads(capsys.readouterr().out)["versions"]
        assert [version["by"] for version in versions] == ["input", "command", "reply", "reply"]
        here = [file.read_bytes() for file in (record.history(id) / "data").iterdir()]
        assert b"Rain.\n" not in here, "`export` has to ask the save"
        pages = []
        exported = versions if id == "heron" else versions[-1:]  # Each one starts a sandbox.
        for version in exported:
            started, to = time.monotonic(), Path(version["id"][:7], id)
            assert main(["export", "june", id, "--version", version["id"][:7], "--to", str(to.parent)]) == 0
            page += f"{version['id'][:7]} exported in {time.monotonic() - started:.1f} s\n"
            assert (to / "photos/1.raw").read_bytes() == photo
            pages.append((to / "page.md").read_text() if (to / "page.md").exists() else None)
            if version["by"] != "input":
                assert os.access(to / "photos/show", os.X_OK)
            assert (to / "photos/cover").is_symlink() == (version["by"] == "command")
        assert pages == [None, None, "Rain.\n", last][-len(exported) :]
        assert ("output" in record.folders(id)) == (id == "heron")
        capsys.readouterr()
        with capsys.disabled():
            print(page)
    assert open_record(Path("june")).state().machines == {}, "what `export` starts is stopped, and not in the record"


async def leave_nothing(provider: SandboxProvider) -> None:
    record = open_record(Path("june"))
    for machines in record.state().machines.values():
        for id in machines:
            await provider.stop(id)
    for id in ("heron", "owl"):
        if save := record.item(id).kept.save:
            await provider.forget(save.id)
