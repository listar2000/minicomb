"""The line that a workspace stands on: what is collected, what lands, and who may change what."""

import asyncio
import os
import random
from pathlib import Path

import pytest

from minicomb.engine import line
from minicomb.engine.copies import Copies
from minicomb.engine.history import Committed, new_id
from minicomb.engine.secrets import Secrets
from minicomb.errors import FileProblem, MinicombError, TransientError, WorkspaceBusy
from minicomb.protocols import SandboxSpec
from minicomb.workspace import kept_version
from tests.support.fakes import FakeSandboxProvider
from tests.support.makers import Machines, repeat
from tests.support.twice import KEY


class Counted:
    """A history that notes the name of each method that is called, and what is said of its commits."""

    def __init__(self, history):
        self.history = history
        self.calls = []
        self.made = []
        """What was said of each commit of the pipeline's own code."""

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
        ws = line.main_workspace(
            history, first, secrets=Secrets([KEY]), repeat=repeat, run=run, on_made=lambda: history.made.append
        )
        history.calls.clear()
        return ws

    yield start
    for history in histories:
        await history.close()


async def files_of(ws):
    return {name: await ws.read(name) for name in await ws.files()}


# What is collected


async def test_a_hundred_writes_are_one_commit(start):
    ws = await start({"a": "1"})
    for number in range(100):
        await ws.write(f"many/{number}", str(number))
        assert await ws.read(f"many/{number}") == str(number)
    await ws.copy("many", "more")
    await ws.remove("many/7*")
    assert ws.line.item.history.calls.count("make") == 0, "until somebody needs the commit, there is none"

    assert (await ws.run("cat more/7; ls many | wc -l")).stdout == "789\n"
    assert ws.line.item.history.calls.count("make") == 1


async def test_a_commit_of_the_pipelines_own_code_reads_no_table(start, monkeypatch):
    """It is made on the event loop, where half a second for 100,000 files would hold up all other items."""
    ws = await start({"a": "1"})
    await ws.write("b", "2")
    with monkeypatch.context() as patch:
        patch.setattr(ws.line.item.history.history._store, "tree", None)
        fork = ws.fork()
    assert ws.line.item.history.calls.count("make") == 1
    assert await files_of(fork) == {"a": "1", "b": "2"}


async def test_a_commit_of_the_pipelines_own_code_says_what_it_changed(start, tmp_path):
    (tmp_path / "large").write_bytes(bytes(5_000_000))
    ws = await start({"a": "1", "b": "2"})
    made = ws.line.item.history.made
    first = await line.commit_of(ws)
    await ws.write("a", "3")
    await ws.write("c", "4")
    await ws.write("d", "5")
    await ws.remove(["b", "d"])
    assert made == [], "until somebody needs the commit, there is none"

    second = await line.commit_of(ws)
    await ws.copy(tmp_path / "large")
    third = await line.commit_of(ws)
    await line.commit_of(ws)

    told = [(one.parent, one.commit, one.changed.first, one.added.first, one.deleted.first) for one in made]
    assert told == [
        (first, second, ("a", "b", "c"), ("c",), ("b",)),
        (second, third, ("large",), ("large",), ()),
    ]


async def test_files_of_this_computer_are_collected_as_they_were(start, tmp_path):
    local = tmp_path / "local"
    (local / "d").mkdir(parents=True)
    (local / "run.sh").write_text(f"echo {KEY}")
    (local / "run.sh").chmod(0o744)
    (local / "d/note").write_text("before")
    (local / "last").symlink_to("d/note")
    os.mkfifo(local / "pipe")
    ws = await start({"old/a": "1", "b/c": "2"})
    await ws.write("b/run.sh", "not executable")
    await ws.copy(local / "run.sh", "b/run.sh")
    await ws.copy(local, "old")
    await ws.copy(local / "last", "last")
    (local / "d/note").write_text("after")
    assert await ws.read("old/d/note") == "before"
    assert ws.line.item.history.calls.count("make") == 0, "until somebody needs the commit, there is none"

    ran = await ws.run("./b/run.sh; readlink last old/last; find . ! -type d | sort | xargs; cat old/d/note")
    names = "./b/c ./b/run.sh ./last ./old/d/note ./old/last ./old/run.sh"
    assert ran.stdout == f"[secret]\nd/note\nd/note\n{names}\nbefore"
    assert ws.line.item.history.calls.count("make") == 1


async def test_a_large_file_of_this_computer_is_brought_at_once(start, tmp_path):
    (tmp_path / "large").write_bytes(bytes(5_000_000))
    ws = await start({})
    await ws.copy(tmp_path / "large")
    (tmp_path / "large").write_bytes(b"after")
    assert await ws.read_bytes("large") == bytes(5_000_000)
    with pytest.raises(FileProblem, match="missing"):
        await ws.copy(tmp_path / "nowhere")


async def test_a_version_of_what_is_collected_stays_as_it_is(start):
    ws = await start({"a": "1"})
    versions = []
    for number in range(3000):  # More than Python can call one in the other.
        await ws.write("a", str(number))
        versions.append(ws.version)
    assert await versions[1234].read("a") == "1234"
    assert await line.commit_of(versions[-1]) == (await line.commits(ws))[1]


async def test_a_change_that_changes_nothing_makes_no_commit(start):
    ws = await start({"a": "1"})
    before = await line.commit_of(ws)
    await ws.write("a", "1")
    await ws.copy("a", "a")
    await ws.remove("b")
    assert await line.commit_of(ws) == before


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
                    await line.commit_of(ws)
        except FileProblem:
            pass
        believed = [*await line.entries(ws)]
        if choice.random() < 0.2:
            assert believed == await ws.line.item.history.files(await line.commit_of(ws))
    at = await line.commit_of(ws)
    assert believed == await ws.line.item.history.files(at)
    assert await line.digest(ws, ("d/",)) == await ws.line.item.history.digest(at, ("d/",))
    assert KEY not in str(believed)
    for version in versions:
        files = await ws.line.item.history.files(await line.commit_of(version))
        assert files == [*await line.entries(version)]
        contents = [await version.read_bytes(file.name) for file in files if file.link is None]
        assert not any(KEY.encode() in content for content in contents)


async def test_a_file_can_have_the_text_that_a_link_leads_to(start):
    """The two have the same hash, and contents are found by theirs."""
    ws = await start({"link": Path("a"), "a": "A", "d/link": Path("a")})
    await ws.write("text", "a")
    await ws.copy("link", "second")
    assert (await ws.run("cat text second", sees=None)).stdout == "aA"
    assert await ws.version.read("text") == "a"


# Many small files


@pytest.mark.parametrize("at_once", [False, True])
async def test_many_small_files_come_together(start, at_once):
    ws = await start({f"many/{number}": str(number) for number in range(300)})
    names = await ws.files()
    views, journeys = ws.line.item.history.history.views, []
    bring = views.bring
    views.bring = lambda files: journeys.append(1) or bring(files)
    if at_once:
        read = await asyncio.gather(*(ws.read(name) for name in names))
    else:
        read = [await ws.read(name) for name in names]
    assert [f"many/{content}" for content in read] == names
    assert len(journeys) <= 3


async def test_a_file_whose_name_is_a_pattern_is_read_too(start):
    names = ["d/*", "d/a", "d/b", "d/!c", "!d"]
    ws = await start({name: name for name in names})
    for name in names:
        assert await ws.read(name) == name


# Changes


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda ws: ws.copy("best", "best"), {"best/page.md": "Best.", "page.md": "Old."}),
        (lambda ws: ws.copy("best", "."), {"page.md": "Best."}),
        (lambda ws: ws.copy("best/page.md", "best"), {"best": "Best.", "page.md": "Old."}),
        (
            lambda ws: ws.copy(".", "best/all"),
            {
                "best/page.md": "Best.",
                "page.md": "Old.",
                "best/all/best/page.md": "Best.",
                "best/all/page.md": "Old.",
            },
        ),
        (
            lambda ws: ws.at("best").copy(".", "new", of=ws),
            {
                "best/page.md": "Best.",
                "best/new/best/page.md": "Best.",
                "best/new/page.md": "Old.",
                "page.md": "Old.",
            },
        ),
    ],
)
async def test_a_folder_can_be_copied_over_or_into_itself(start, change, expected):
    ws = await start({"best/page.md": "Best.", "page.md": "Old."})
    await change(ws)
    assert await files_of(ws) == expected


@pytest.mark.parametrize(
    "use",
    [
        lambda ws, here: ws.write("loop", "x"),
        lambda ws, here: ws.write("loop/more/x", "x"),
        lambda ws, here: ws.read("notes"),
        lambda ws, here: ws.write("notes", "x"),
        lambda ws, here: ws.write("page.md/more.md", "x"),
        lambda ws, here: ws.write("x" * 300, "x"),
        lambda ws, here: ws.copy("notes", "page.md/notes"),
        lambda ws, here: ws.copy(here / "notes", "page.md/notes"),
        lambda ws, here: ws.copy(here / "missing", "notes"),
        lambda ws, here: ws.copy(here / "notes/one.md", "."),
        lambda ws, here: ws.at("notes").copy("one.md", "."),
        lambda ws, here: ws.read("no\0name"),
        lambda ws, here: ws.json("deep.json"),
        lambda ws, here: ws.at("page.md").files(),
        lambda ws, here: ws.at("page.md/x").write("a", "x"),
        lambda ws, here: ws.at("link").read("one.md"),
        lambda ws, here: ws.at("link").run("ls"),
        lambda ws, here: ws.at("link").fetch(),
        lambda ws, here: ws.at("notes").read("../page.md"),
        lambda ws, here: ws.at("notes").read("up"),
    ],
)
async def test_what_an_agent_left_in_the_way_is_a_file_problem(start, tmp_path, use):
    links = {"loop": Path("loop"), "link": Path("notes"), "notes/up": Path("../page.md")}
    ws = await start({"page.md": "Page.", "notes/one.md": "One.", "deep.json": "[" * 100_000, **links})
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes/one.md").write_text("Local.")
    before = await line.commit_of(ws)
    with pytest.raises(FileProblem):
        await use(ws, tmp_path)
    assert await line.commit_of(ws) == before


async def test_a_folder_of_the_record_can_be_copied_and_not_changed(start, tmp_path):
    ws = await start({})
    (tmp_path / "logs/trial").mkdir(parents=True)
    (tmp_path / "logs/trial/log").write_text("Log.")
    (tmp_path / "logs/last").symlink_to("trial/log")
    (tmp_path / "logs/out").symlink_to("/etc")
    logs = kept_version(tmp_path / "logs")

    await ws.copy("trial", of=logs)
    await ws.copy(".", "all", of=logs.at("trial"))
    await ws.copy("last", "link", of=logs)
    known = await logs.hashes()
    assert await ws.hashes() == {
        "all/log": known["trial/log"],
        "link": known["last"],
        "trial/log": known["trial/log"],
    }
    assert [file.name for file in await line.entries(logs, ("trial/",))] == ["trial/log"]
    assert await line.digest(logs.at("trial")) == await line.digest(ws.at("all"))
    with pytest.raises(FileProblem):
        await ws.copy("out/passwd", "x", of=logs)
    with pytest.raises(MinicombError):
        logs.fork()
    with pytest.raises(MinicombError):
        await line.branch(logs)


# Landing


async def test_calls_that_start_together_start_from_the_same_files(start):
    ws = await start({"a": "1"})
    seen = []

    async def call(name):
        with line.claiming(ws, (name,)):
            mine = await line.branch(ws)
            seen.append(await mine.files())
            await mine.write(name, name)
            await line.land(mine, ws, only=(name,))

    await asyncio.gather(*(call(name) for name in "bcd"), ws.write("e", "e"))
    assert seen == [["a"]] * 3
    assert await files_of(ws) == {"a": "1", "b": "b", "c": "c", "d": "d", "e": "e"}


async def test_calls_that_are_reused_together_start_from_the_same_files_too(start):
    """Reusing a call may take no time at all. If the next one then started from what it landed, it would have another
    key, and its agent would work again."""
    ws = await start({"a": "1"})
    ended = []
    for name in "bcd":
        mine = await line.branch(ws)
        await mine.write(name, name)
        ended.append(await line.commits(mine))
    history = ws.line.item.history.history
    land, seen = history.land, []

    async def land_at_once(onto, base, end, id, **limits):
        return Committed(end) if onto == base else await land(onto, base, end, id, **limits)

    async def call(base, end):
        seen.append(await line.digest(await line.branch(ws)))
        await line.land_commits(ws, base, end)

    history.land = land_at_once
    await asyncio.gather(*(call(*commits) for commits in ended))
    assert len(seen) == 3 and len(set(seen)) == 1
    assert await ws.files() == ["a", "b", "c", "d"]


async def test_writes_and_landings_at_once_all_count(start):
    ws = await start({})

    async def call(number):
        mine = await line.branch(ws)
        await mine.write(f"call/{number}", "")
        await line.land(mine, ws)

    await asyncio.gather(*(call(number) for number in range(20)), *(ws.write(f"own/{n}", "") for n in range(20)))
    assert len(await ws.files()) == 40


async def test_only_what_changed_and_may_land_does(start):
    ws = await start({"a": "1", "b": "2", "d/x": "3"})
    mine = await line.branch(ws)
    await mine.write("a", "mine")
    await mine.write("b", "mine")
    await mine.write("d/new", "mine")
    await mine.write("d/scratch", "mine")
    await mine.remove("d/x")
    await ws.write("d/other", "4")

    done = await line.land(mine, ws, only=("a", "d/new"))

    names = done.changed.first, done.put_back.first, done.left_out.first
    assert names == (("a", "d/new"), ("b", "d/x"), ("d/scratch",))
    assert (done.added.first, done.deleted.first) == (("d/new",), ())
    assert done.lands == await line.commit_of(mine)
    assert done.commit == await line.commit_of(ws)
    assert await files_of(ws) == {"a": "mine", "b": "2", "d/new": "mine", "d/other": "4", "d/x": "3"}


async def test_a_conflict_changes_nothing(start):
    ws = await start({"a": "1"})
    mine = await line.branch(ws)
    await mine.write("a", "mine")
    await mine.write("b", "mine")
    await ws.write("a", "ours")
    with pytest.raises(WorkspaceBusy, match="a"):
        await line.land(mine, ws)
    assert await files_of(ws) == {"a": "ours"}


async def test_a_call_that_ended_before_can_land_again(start):
    ws = await start({"d/a": "1"})
    mine = await line.branch(ws.at("d"))
    await mine.write("a", "2")
    base, end = await line.commits(mine)

    fork = ws.fork()
    await fork.write("d/b", "3")
    done = await line.land_commits(fork.at("d"), base, end)
    assert done.changed.first == ("a",)
    assert await files_of(fork) == {"d/a": "2", "d/b": "3"}
    assert await line.version_at(ws, end, "d").read("a") == "2"
    assert await files_of(ws) == {"d/a": "1"}


async def test_a_landing_that_is_cancelled_leaves_the_line_in_order(start):
    ws = await start({"a": "old"})
    for wait in range(12):
        mine = await line.branch(ws)
        await mine.write("a", f"{wait}")
        landing = asyncio.create_task(line.land(mine, ws))
        for _ in range(wait):
            await asyncio.sleep(0)
        landing.cancel()
        await asyncio.wait([landing])
        await ws.write("b", f"{wait}")
        assert (await ws.read("a") == f"{wait}") == (not landing.cancelled())
        assert await ws.read("b") == f"{wait}"


# Claims


@pytest.mark.parametrize(
    ("one", "other", "busy"),
    [
        ([("a/",)], [("a/b",)], True),
        ([("a/",)], [("b/",)], False),
        ([None], [()], False),
        ([None], [("a",)], True),
        ([()], [None], False),
        ([("a/", "!a/b")], [("a/b",)], False),
        ([("a/", "!a/b"), ("a/b",)], [("a/b",)], True),
        ([("**/*.md",)], [("d/x.md",)], True),
    ],
)
async def test_calls_that_run_at_once_may_not_write_the_same(start, one, other, busy):
    ws = await start({})
    with line.claiming(ws, *one):
        with line.claiming(ws.fork(), *other):
            pass  # A fork is a line of its own.
        if busy:
            with pytest.raises(WorkspaceBusy), line.claiming(ws, *other):
                pass
        else:
            with line.claiming(ws, *other):
                pass
    with line.claiming(ws, *other):
        pass  # The first call has ended.


async def test_claims_are_compared_as_the_whole_workspace_sees_them(start):
    ws = await start({})
    with line.claiming(ws.at("a"), ("b",)):
        with line.claiming(ws, ("b",)), line.claiming(ws.at("c"), None):
            pass
        with pytest.raises(WorkspaceBusy, match="a/b"), line.claiming(ws, ("a/b",)):
            pass


# Steps


async def test_the_code_of_a_step_may_not_change_what_the_step_does_not_write(start):
    ws = await start({"spec/a": "1", "task/a": "2", "log": "3", "spec/run": "4"})
    mine = await line.branch(ws, may_change=("task/",))
    before = mine.version

    for wrong in [
        mine.write("spec/a", "x"),
        mine.copy("task", "spec"),
        mine.copy("task/a", "log"),
        mine.copy(Path(__file__), "log"),
        mine.remove("spec/a"),
        mine.remove("**"),
        mine.at("spec").write("a", "x"),
        mine.copy(".", ".", of=ws.at("task")),
    ]:
        with pytest.raises(MinicombError, match="writes"):
            await wrong
    assert await mine.hashes() == await before.hashes()

    await mine.write("task/a", "new")
    await mine.write("spec/new", "It was not there before.")
    await mine.write("spec/new", "So it is the step's own.")
    await mine.remove("spec/new")
    await mine.write("spec/a", "1")
    await mine.fork().write("spec/a", "Nobody sees it.")

    call = await line.branch(mine)
    await call.write("log", "A call in the step may use it as scratch.")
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
    ws = await start({"a": "1", "d/a": "2", "d/b": "3", "h/a": "4", "h/b": "5", "e/x": "6", "*": "7", "l": Path("h/a")})
    check = await line.branch(ws, sees=("d/", "l", "!d/b"), writes=("e/",))

    assert await check.files() == ["d/a", "e/x", "l"]
    assert (await check.run("find . -type f | sort", writes=None)).stdout == "./d/a\n./e/x\n"
    assert not await check.exists("d/new"), "that would be covered"
    assert not await check.exists("app") and not await check.files("app/*"), "nobody hides it"
    whole = check.fork()
    await whole.copy(".", "z", of=check)
    assert await whole.files("z") == ["z/d/a", "z/e/x", "z/l"]
    for hidden in [
        check.read("a"),
        check.exists("d/b"),
        check.exists("h/*"),
        check.files("h/"),
        check.hashes("h/a"),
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
    await check.write("e/found", "evidence")
    await line.land(check, ws, only=("e/",))
    assert await ws.read("h/a") == "4"
    assert await ws.read("e/found") == "evidence"


@pytest.mark.parametrize("sees", [("**/*.md",), ("!**/*.md",), ("many/",), ("!many/",), (), ("*",)])
async def test_what_a_check_starts_from_is_in_the_history_too(start, sees):
    files = {f"many/{number}/{name}": "" for number in range(150) for name in ("a.md", "b")}
    ws = await start({**files, "*x": "", "y.md": ""})
    check = await line.branch(ws, sees=sees)
    expected = await ws.files(*sees) if sees else []
    assert await check.files() == expected
    assert [file.name for file in await check.line.item.history.files(await line.commit_of(check))] == expected


async def test_a_branch_that_has_ended_takes_no_change_and_loses_none(start, tmp_path):
    ws = await start({"a": "1"})
    (tmp_path / "new").write_text("2")
    mine = await line.branch(ws)
    writing = [asyncio.create_task(mine.at("d").write(f"{number}", "x")) for number in range(3)]
    await asyncio.sleep(0)
    await line.end(mine)
    written = [
        f"d/{number}" for number, done in enumerate(await asyncio.gather(*writing, return_exceptions=True)) if not done
    ]
    for change in [
        mine.write("late", "x"),
        mine.at("d").write_json("late", 1),
        mine.copy("a", "late"),
        mine.copy(tmp_path / "new"),
        mine.remove("a"),
        line.land(await line.branch(mine), mine),
    ]:
        with pytest.raises(MinicombError, match="has ended"):
            await change

    assert await mine.read("a") == "1"
    await mine.fork().write("a", "Nobody sees it.")
    await line.land(mine, ws)
    assert await ws.files() == ["a", *written], "whoever was told that it is written finds it"


# Views


async def test_the_turns_of_an_agent(start, tmp_path):
    ws = await start({"d/a": "1", "d/secret": "2", "corpus/x": "3"})
    (tmp_path / "local").mkdir()
    (tmp_path / "local/y").write_text("4")
    kept = kept_version(tmp_path).at("local")
    view = await line.open_view(
        ws.at("d"),
        sees=("a",),
        writes=("b",),
        reading={"one": ws.at("corpus"), "two": tmp_path / "local", "three": kept, "four": ws.version},
        env={"NAME": "value"},
    )
    shown = await view.exec("ls; cat /reading/one/x /reading/two/y /reading/three/y; ls /reading/four")
    assert shown.stdout == "a\n344corpus\nd\n"
    await view.exec("echo -n $NAME > b; echo -n 5 > c")
    done = await view.keep()
    assert (done.changed.first, done.left_out.first) == (("b",), ("c",))
    assert await files_of(ws) == {"d/a": "1", "d/b": "value", "d/secret": "2", "corpus/x": "3"}

    await ws.write("d/a", "new")
    await view.update()
    await view.exec("cat a c >> b")
    paused = await view.pause()
    assert await ws.read("d/b") == "value", "nothing lands yet"
    assert await line.version_at(ws, paused.commit).read("d/b") == "valuenew5"
    await view.exec("echo -n ! >> b")
    await ws.write("d/a", "newer")
    await view.keep()
    assert await ws.read("d/b") == "valuenew5!"
    assert await ws.read("d/a") == "newer"

    await view.update()
    await view.exec("echo -n lost > b")
    await view.update()  # Nobody ended that turn.
    assert (await view.exec("cat a b c")).stdout == "newervaluenew5!5"
    assert not (await view.keep()).changed.count
    await view.close()
    await view.close()


async def test_a_command_that_broke_off_runs_again_from_the_start(start, world):
    ws = await start({"a": "1"})
    world.command_errors += [TransientError("overloaded")]
    ran = await ws.run("echo -n 2 >> a", writes="a")
    assert (ran.exit_code, ran.changed) == (0, ("a",))
    assert await ws.read("a") == "12"


async def test_a_command_that_fails_keeps_what_it_may_write(start):
    ws = await start({"a": "1"})
    ran = await ws.run("echo -n 2 > a; exit 3", writes="a")
    assert (ran.exit_code, ran.changed, await ws.read("a")) == (3, ("a",), "2")


async def test_a_link_that_is_copied_without_a_name_keeps_its_own(start, tmp_path, monkeypatch):
    (tmp_path / "v3.txt").write_text("Three.")
    (tmp_path / "latest.txt").symlink_to("v3.txt")
    (tmp_path / "d").mkdir()
    ws = await start({})
    await ws.copy(tmp_path / "latest.txt")
    assert await ws.files() == ["latest.txt"]
    (tmp_path / "d/a").write_text("1")
    monkeypatch.chdir(tmp_path / "d")
    await ws.copy(Path("."))
    assert await ws.files() == ["d/a", "latest.txt"]


@pytest.mark.parametrize(
    "use",
    [
        lambda ws: ws.write("\ud83d.md", "x"),
        lambda ws: ws.read("\ud83d.md"),
        lambda ws: ws.at("\ud83d").read("page.md"),
        lambda ws: ws.write("page.md", "\ud83d"),
        lambda ws: ws.write_json("page.json", {"title": "\ud83d"}),
    ],
    ids=["a name to write", "a name to read", "a folder", "a text", "JSON"],
)
async def test_half_an_emoji_as_models_write_it_is_a_file_problem(start, use):
    ws = await start({})
    with pytest.raises(FileProblem) as told:
        await use(ws)
    str(told.value).encode()


async def test_a_copy_for_python_has_a_link_that_leads_to_the_workspace_itself(start):
    ws = await start({"index.js": "x", "node_modules/birds": Path("..")})  # As npm makes it.
    assert await ws.read("node_modules/birds/index.js") == "x"
    folder = await ws.fetch()
    assert (folder / "node_modules/birds/index.js").exists()
    assert not (await ws.at("node_modules").fetch() / "birds").is_symlink(), "it leads out of what is copied"


async def test_what_cannot_land_is_not_blamed_on_a_call_that_never_was(start):
    ws = await start({"x": "a file"})
    mine = await line.branch(ws)
    await mine.remove("x")
    await mine.write("x/page.md", "Page.")
    with pytest.raises(WorkspaceBusy) as busy:
        await line.land(mine, ws, only=("x/**",))
    assert "another call" not in str(busy.value)
