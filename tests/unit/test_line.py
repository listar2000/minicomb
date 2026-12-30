"""The line that a workspace stands on: what is collected, what lands, and who may change what."""

import asyncio
import random
from pathlib import Path
from unittest.mock import Mock

import pytest

from minicomb.engine import line
from minicomb.engine.copies import Copies
from minicomb.engine.trees import new_id
from minicomb.errors import FileProblem, MinicombError, TransientError, WorkspaceBusy
from minicomb.protocols import SandboxSpec
from minicomb.workspace import kept_version
from tests.support.fakes import FakeSandboxProvider
from tests.support.makers import Machines, repeat
from tests.support.twice import KEY
from tests.support.world import write_files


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
        maker = Machines(Copies, FakeSandboxProvider(), SandboxSpec(), own_system=False)
        history = await maker.make(tmp_path / f"record-{len(histories)}")
        histories.append(history)
        given = tmp_path / f"files-{len(histories)}"
        given.mkdir()
        write_files(given, files)
        first = await history.begin(given, new_id())
        return line.main_workspace(history, first, repeat=repeat, run=run, on_made=lambda: lambda made: None)

    yield start
    for history in histories:
        await history.close()


# What is collected


async def test_what_was_written_is_still_there_if_its_commit_cannot_be_kept(start, monkeypatch):
    ws = await start({"a": "1"})
    await ws.write("a", "2")
    with monkeypatch.context() as patch:
        patch.setattr(ws.line.item.history._store, "add", Mock(side_effect=OSError("No space left on device")))
        with pytest.raises(OSError, match="No space left"):
            ws.fork()
    assert await ws.read("a") == await ws.fork().read("a") == "2"


ODD = ["a", "b", "d/a", "d/b", "d/e/a", "*", "!x", "\udcff", "k y", "d", f"p{KEY}"]


@pytest.mark.parametrize("seed", range(8))
async def test_the_line_and_the_history_agree(start, tmp_path, seed):
    """The line says at once what it then has. If the history made something else of the same changes, the next step
    would see files that nobody has."""
    choice = random.Random(seed)
    ws = await start({"a": "1", "d/a": "2", "d/e/a": "3", "l": Path("d"), "d/up": Path("../b"), "out": Path("/etc")})
    await ws.run("chmod +x d/a", writes=None)
    folders = [ws, ws.at("d"), ws.at("new")]
    (tmp_path / "local/x").mkdir(parents=True)
    (tmp_path / "local/x/a").write_text(f"local {KEY}")
    versions = [ws.version]
    for _ in range(60):
        at, name = choice.choice(folders), choice.choice([*ODD, "l", "l/a", "d/up", "out", "out/x", "../b", "."])
        other = choice.choice([*ODD, "l", "l/a", "."])
        try:
            match choice.randrange(8):
                case 0 | 1:
                    await at.write(name, choice.choice(["1", "2", KEY]))
                case 2:
                    await at.copy(name, other)
                case 3:
                    await at.copy(name, other, of=choice.choice(versions))
                case 4:
                    await at.remove(choice.choice(["a", "d/", "d/e", "**/a", "l", "!d", "*"]))
                case 5:
                    await at.copy(tmp_path / choice.choice(["local", "local/x/a"]), other)
                case 6:
                    versions.append(ws.version)
                case 7 if choice.random() < 0.3:
                    line.commit_of(ws)
        except FileProblem:
            pass
        believed = [*await line.entries(ws)]
        if choice.random() < 0.2:
            assert believed == await ws.line.item.history.files(line.commit_of(ws))
    assert believed == await ws.line.item.history.files(line.commit_of(ws))
    assert KEY not in str(believed)
    for version in versions:
        files = await ws.line.item.history.files(line.commit_of(version))
        assert files == [*await line.entries(version)]
        contents = [await version.read_bytes(file.name) for file in files if file.link is None]
        assert not any(KEY.encode() in content for content in contents)


# Changes


@pytest.mark.parametrize(
    "use",
    [
        lambda ws: ws.write("x" * 300, "x"),
        lambda ws: ws.write("\ud83d.md", "Half an emoji, as models write it."),
        lambda ws: ws.write("page.md", "\ud83d"),
        lambda ws: ws.json("deep.json"),
        lambda ws: ws.at("notes").copy("one.md", "."),
        lambda ws: ws.at("page.md").files(),
        lambda ws: ws.at("page.md/x").write("a", "x"),
        lambda ws: ws.at("link").read("one.md"),
        lambda ws: ws.at("link").run("ls"),
    ],
)
async def test_what_an_agent_got_wrong_is_a_file_problem(start, use):
    ws = await start({"page.md": "Page.", "notes/one.md": "One.", "deep.json": "[" * 100_000, "link": Path("notes")})
    with pytest.raises(FileProblem) as told:
        await use(ws)
    str(told.value).encode()  # The agent gets it to read.


async def test_a_folder_of_the_record_can_be_copied_and_not_changed(start, tmp_path):
    ws = await start({})
    write_files(tmp_path / "logs", {"trial/log": "Log.", "last": Path("trial/log"), "out": Path("/etc")})
    logs = kept_version(tmp_path / "logs")

    await ws.copy(".", "all", of=logs.at("trial"))
    await ws.copy("last", "link", of=logs)
    known = await logs.hashes()
    assert await ws.hashes() == {"all/log": known["trial/log"], "link": known["last"]}
    view = await line.open_view(ws, reading={"trial": logs.at("trial")})
    assert (await view.exec("ls /reading/trial")).stdout == "log\n"
    await view.close()
    with pytest.raises(FileProblem):
        await ws.copy("out/passwd", "x", of=logs)
    with pytest.raises(MinicombError):
        logs.fork()
    with pytest.raises(MinicombError):
        await line.branch(logs)  # As for a check of it.


# Landing


async def test_calls_that_are_reused_together_start_from_the_same_files(start):
    """C7. Reusing a call takes hardly any time, but no landing may be over before the other tasks have begun. Otherwise
    the next call would start from what it landed and have another key, and its agent would work again."""
    ws = await start({"a": "1"})
    ended, seen = [], []
    for name in "bcd":
        mine = await line.branch(ws)
        await mine.write(name, name)
        ended.append(line.commits(mine))

    async def call(base, end):
        seen.append(line.commits(await line.branch(ws)))
        await line.land_commits(ws, base, end)

    await asyncio.gather(*(call(*commits) for commits in ended))
    assert len(seen) == 3 and len(set(seen)) == 1
    assert await ws.files() == ["a", "b", "c", "d"]


# Steps


async def test_the_code_of_a_step_may_use_what_nobody_else_sees_as_scratch(start):
    ws = await start({"spec/a": "1", "task/a": "2", "log": "3"})
    mine = await line.branch(ws, may_change=("task/",))
    before = mine.version

    await mine.write("spec/new", "It was not there before.")
    await mine.write("spec/new", "So it is the step's own.")
    await mine.remove("spec/new")
    await mine.write("spec/a", "1")
    await mine.fork().write("spec/a", "Nobody sees it.")

    call = await line.branch(mine)
    await call.write("log", "A call in the step may use it too.")
    await line.land(call, mine)
    with pytest.raises(MinicombError, match="log"):
        await mine.write("log", "x")
    await mine.copy("log", of=before)  # As it was when the step began.
    assert await mine.read("log") == "3"


async def test_what_a_step_has_to_leave_is_judged_as_it_will_be(start):
    ws = await start({"data/a": "1", "old": "2"})
    mine = await line.branch(ws)
    await mine.write("scratch", "It does not land.")
    await mine.run("ln -s scratch link; ln -s data/a good; ln -s /etc/passwd out; ln -s nowhere bad", writes=None)
    await mine.write("d/x", "x")
    await mine.remove("old")
    writes = ("link", "good", "out", "bad", "d/", "e/", "d/y", "old", "none/*.md", "data/a")

    assert await line.missing(mine, writes) == ["out", "bad", "e/", "d/y", "old"]
    assert await line.missing(mine, writes, onto=ws) == ["link", "out", "bad", "e/", "d/y", "old"]
    assert await line.missing(mine.at("d"), ("x", "y", "z/")) == ["y", "z/"]


# Checks


async def test_a_check_has_only_what_it_sees_or_writes(start):
    ws = await start({"a": "1", "d/a": "2", "d/b": "3", "h/a": "4", "e/x": "6", "*": "7", "l": Path("h/a")})
    check = await line.branch(ws, sees=("d/", "l", "!d/b"), writes=("e/",))

    assert await check.files() == ["d/a", "e/x", "l"]
    assert not await check.exists("d/new"), "that would be covered"
    assert not await check.exists("app") and not await check.files("app/*"), "nobody hides it"
    whole = check.fork()
    await whole.copy(".", "z", of=check)
    assert await whole.files("z") == ["z/d/a", "z/e/x", "z/l"]
    for hidden in [
        check.read("a"),
        check.exists("d/b"),
        check.files("h/"),
        check.fetch("h/"),
        check.copy("h", "x"),
        check.fork().read("h/a"),
        check.version.read("h/a"),
        check.at("h").read("a"),
        check.run("ls", sees="h/"),
    ]:
        with pytest.raises(MinicombError, match="sees") as error:
            await hidden
        assert not isinstance(error.value, FileProblem), "no agent can do anything about it"
    with pytest.raises(FileProblem, match="missing"):
        await check.read("l")  # Whoever made the link decides where it leads.

    await check.write("h/a", "its own")
    assert await check.read("h/a") == "its own"


async def test_a_branch_that_has_ended_takes_no_change_and_loses_none(start, tmp_path):
    ws = await start({"a": "1"})
    mine = await line.branch(ws)
    writing = [asyncio.create_task(mine.at("d").write(f"{number}", "x")) for number in range(3)]
    await asyncio.sleep(0)
    await line.end(mine)
    written = [
        f"d/{number}" for number, done in enumerate(await asyncio.gather(*writing, return_exceptions=True)) if not done
    ]
    for change in [
        mine.at("d").write("late", "x"),
        mine.copy("a", "late"),
        mine.copy(Path(__file__)),
        mine.remove("a"),
        line.land(await line.branch(mine), mine),
    ]:
        with pytest.raises(MinicombError, match="has ended"):
            await change

    await line.land(mine, ws)
    assert await ws.files() == ["a", *written], "whoever was told that it is written finds it"


# Views


async def test_what_a_reply_did_that_nobody_ended_is_dropped(start):
    ws = await start({"a": "1"})
    view = await line.open_view(ws, writes=("a",))
    await view.begin(1, "")
    await view.exec("echo -n lost > a")
    await view.begin(2, "")
    assert (await view.exec("cat a")).stdout == "1"
    assert not (await view.keep()).changed.count
    await view.close()


async def test_a_command_that_broke_off_runs_again_from_the_start(start, world):
    ws = await start({"a": "1"})
    world.command_errors += [TransientError("overloaded")]
    ran = await ws.run("echo -n 2 >> a", writes="a")
    assert (ran.exit_code, ran.changed) == (0, ("a",))
    assert await ws.read("a") == "12"


async def test_a_link_that_is_copied_without_a_name_keeps_its_own(start, tmp_path, monkeypatch):
    write_files(tmp_path, {"v3.txt": "Three.", "latest.txt": Path("v3.txt"), "d/a": "1"})
    ws = await start({})
    await ws.copy(tmp_path / "latest.txt")
    monkeypatch.chdir(tmp_path / "d")
    await ws.copy(Path("."))
    assert await ws.files() == ["d/a", "latest.txt"]


async def test_what_cannot_land_is_not_blamed_on_a_call_that_never_was(start):
    ws = await start({"x": "a file"})
    mine = await line.branch(ws)
    await mine.remove("x")
    await mine.write("x/page.md", "Page.")
    with pytest.raises(WorkspaceBusy) as busy:
        await line.land(mine, ws, only=("x/**",))
    assert "another call" not in str(busy.value)
