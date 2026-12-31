"""The rules of contributing/history.md as tests, for any implementation of a history.

A module with a fixture `maker` imports them all, and so has them for its implementation. Most are rows of a table. A
row says what comes out in plain words, so it checks the model of the rules as well.
"""

from __future__ import annotations

import asyncio
import shlex
import stat
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import pytest
import pytest_asyncio

from minicomb.engine.files.history import Bring, Change, Copy, Reading, Remove, ViewSpec, Write
from minicomb.engine.files.trees import CommitId, Committed, Names, new_id
from minicomb.errors import FileProblem, TransientError
from tests.support import model
from tests.support.model import File, Link, Patterns, Pipe
from tests.support.twice import KEY, LEFT, Item, Maker, View, change, cut_off, lay_out, left_running, look_at, tree

type Files = Mapping[str, str | File | Link]

RUN = File(b"run", executable=True)
D: Files = {"d/a": "1", "d/b": "2"}
ODD = "\udcff\udcfe"
"""A name of two bytes that are no UTF-8."""


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def shared(maker: Maker, tmp_path_factory) -> AsyncIterator[Item]:
    """One item for many tests, because each item may need a machine."""
    item = Item(await maker.make(tmp_path_factory.mktemp("shared") / "record"))
    await item.begin({})
    yield item
    await item.history.close()


async def commit_of(item: Item, files: Files, folder: Path) -> str:
    """A commit with these files."""
    lay_out(tree(files), folder)
    return await item.change(next(iter(item.trees)), Bring(folder, "."))


# What a view shows


@dataclass(frozen=True)
class Shows:
    rule: str
    what: str
    given: Files
    shown: Collection[str]
    sees: Patterns = None
    writes: Patterns = ()
    evidence: Sequence[Patterns] = ()
    folder: str = "."


SHOWS = [
    Shows("S1", "only what is covered", {"a": "1", "d/b": "2", "d/secret/c": "3"}, ["d/b"], sees=("d/b",)),
    Shows("S1", "what it may write", {"a": "1", "b": "2", "c": "3"}, ["a", "b"], sees=("a",), writes=("b",)),
    Shows("S1", "a ! hides nothing it may write", D, ["d/b"], sees=("!d/",), writes=("d/b",)),
    Shows("S1", "a ! stays when it may write", {"a": "1", "b": "2", "c": "3"}, ["a", "b"], sees=("!c",), writes=("b",)),
    Shows("S1", "nothing", {"a": "1", "d/b": "2"}, [], sees=()),
    Shows("S1", "no name of a hidden folder", {"d/hidden/c": "1", "d/e/a.md": "2"}, ["d/e/a.md"], sees=("**/*.md",)),
    Shows("S1", "names that are no text", {f"d/{ODD}": "1", ODD: "2"}, [f"d/{ODD}"], sees=("d/*",)),
    Shows("S3", "evidence", {"a": "1", "report/x": "2", "b": "3"}, ["a", "report/x"], ("a",), evidence=(("report/",),)),
    Shows("S3", "evidence beside a !", {"a": "1", "r": "2", "b": "3"}, ["a", "r"], sees=("!b",), evidence=(("r",),)),
    Shows(
        "S3", "evidence of two", {"a": "1", "b": "2", "c": "3"}, ["a", "b"], (), evidence=(("*", "!b", "!c"), ("b",))
    ),
    Shows("S8", "only its folder", {"a": "1", "d/a": "2", "d/e/b": "3"}, ["a", "e/b"], folder="d"),
    Shows("S8", "patterns from its folder", {"b": "1", "d/b": "2", "d/d/b": "3"}, ["b"], sees=("b",), folder="d"),
    Shows("S8", "a folder that is not there yet", {"a": "1"}, [], folder="d/e"),
    Shows("S9", "a link without its target", {"to": Link("x/a"), "x/a": "1"}, ["to"], sees=("to",)),
    Shows("S9", "a link to a folder", {"to": Link("d"), "d/a": "1"}, ["to"], sees=("to",)),
]


def named(case: object) -> str:
    return f"{getattr(case, 'rule', '')} {getattr(case, 'what', '')}".strip().replace(" ", "-")


@pytest.mark.parametrize("case", SHOWS, ids=named)
async def test_what_a_view_shows(shared, tmp_path, case):
    at = await commit_of(shared, case.given, tmp_path)
    view = await shared.open(at, case.sees, case.writes, case.evidence, case.folder)
    assert sorted(view.model.shown()) == sorted(case.shown)
    await view.close()


# What becomes of a reply


@dataclass(frozen=True)
class Reply:
    rule: str
    what: str
    given: Files
    do: str
    commit: Files
    """All that the commit has to hold."""
    writes: Patterns = None
    put_back: Collection[str] = ()
    left_out: Collection[str] = ()
    beside: Files | None = None
    """What the next reply finds that is not in the commit."""
    sees: Patterns = None
    folder: str = "."


TURNS = [
    # What it may write
    Reply("W1", "changed, added and gone", D, "echo -n 3 > d/a; rm d/b; echo -n 4 > c", {"d/a": "3", "c": "4"}),
    Reply("W1", "only what is covered", D, "echo -n 3 > d/a; rm d/b", {**D, "d/a": "3"}, ("d/a",), ["d/b"]),
    Reply("W1", "a file moved to another folder", D, "mkdir e; mv d/a e/a", {"d/b": "2", "e/a": "1"}),
    Reply("W1", "a folder moved", D, "mv d e", {"e/a": "1", "e/b": "2"}, ("d/", "e/")),
    Reply("W1", "a folder cleared and made again", D, "rm -r d; mkdir d; echo -n 3 > d/c", {"d/c": "3"}, ("d/",)),
    Reply("W1", "a file in place of a folder", D, "rm -r d; echo -n 3 > d", {"d": "3"}, ("d",)),
    Reply("W1", "a folder in place of a file", {"a": "1"}, "rm a; mkdir a; echo -n 2 > a/b", {"a/b": "2"}, ("a",)),
    Reply("W1", "an empty file", {"a": "1"}, ": > a", {"a": ""}),
    Reply("W1", "the same length", {"a": "1"}, "echo -n 2 > a", {"a": "2"}),
    Reply("W1", "the same length and time", {"a": "1"}, "cp -p a t; echo -n 2 > a; touch -r t a; rm t", {"a": "2"}),
    Reply("W1", "a hard link", {"a": "1"}, "ln a b; echo -n 2 > b", {"a": "2", "b": "2"}),
    Reply(
        "W1", "names that are no text", {ODD: "1"}, r"mv $'\xff\xfe' $'\xfe'; echo -n 2 > $'a\nb'",
        {"\udcfe": "1", "a\nb": "2"},
    ),
    # What it may not write
    Reply("W2", "changed", {"a": "1"}, "echo -n 2 > a", {"a": "1"}, (), ["a"]),
    Reply("W2", "removed", D, "rm -r d", D, (), ["d/a", "d/b"]),
    Reply("W2", "made executable", {"a": "1"}, "chmod +x a", {"a": "1"}, (), ["a"]),
    Reply("W2", "ends as it began", {"a": "1"}, "rm a; echo -n 1 > a", {"a": "1"}, ()),
    Reply("W2", "a link in place of a file", {"a": "1", "b": "1"}, "ln -sf b a", {"a": "1", "b": "1"}, (), ["a"]),
    Reply("W2", "an empty folder in place of a file", {"a": "1"}, "rm a; mkdir a", {"a": "1"}, (), ["a"]),
    Reply("W2", "a file in place of a folder", D, "rm -r d; echo -n 3 > d", D, (), ["d/a", "d/b"], ["d"]),
    Reply("W2", "moved away", D, "mv d/a c", {**D, "c": "1"}, ("c",), ["d/a"]),
    Reply("W2", "what it does not see", {"a": "1", "h/x": "2"}, "rm -r *", {"h/x": "2"}, ("a",), sees=()),
    Reply("W2", "names that are no text", {ODD: "1"}, r"rm $'\xff\xfe'", {ODD: "1"}, (), [ODD]),
    Reply("W3", "new", {"a": "1"}, "mkdir n; echo -n 2 > n/x", {"a": "1"}, (), [], ["n/x"], {"n/x": "2"}),
    Reply("W3", "in a folder made anew", D, "rm -r d; mkdir d; touch d/c", D, (), ["d/a", "d/b"], ["d/c"], {"d/c": ""}),
    Reply("W3", "a link", {"a": "1"}, "ln -s a l", {"a": "1"}, (), [], ["l"], {"l": Link("a")}),
    Reply("W3", "a hidden file's name", {"h": "2"}, "echo -n 3 > h", {"h": "2"}, (), [], ["h"], {"h": "3"}, sees=()),
    Reply("W3", "a hidden folder's name", {"h/x": "2"}, "echo -n 3 > h", {"h/x": "2"}, (), [], ["h"], {"h": "3"}, ()),
    # A file and a folder of one name
    Reply("W4", "a folder on the way becomes a file", D, "rm -r d; echo 3 > d", {"d/b": "2"}, ("d/a",), ["d/b"], ["d"]),
    Reply(
        "W4", "a folder on the way becomes a link", {**D, "e/a": "5"}, "rm -r d; ln -s e d", {"d/b": "2", "e/a": "5"},
        ("d/a",), ["d/b"], ["d"],
    ),
    Reply("W4", "a file on the way", {"a": "1"}, "rm a; mkdir a; echo 2 > a/b", {"a": "1"}, ("a/b",), ["a"], ["a/b"]),
    Reply(
        "W4", "a hidden file on the way", {"a": "1"}, "mkdir a; echo -n 2 > a/b", {"a": "1"}, ("a/b",), [], ["a/b"],
        {"a/b": "2"}, sees=(),
    ),
    Reply(
        "W4", "a folder in the way", {"x.md/a": "1"}, "rm -r x.md; echo 2 > x.md", {"x.md/a": "1"}, ("*.md",),
        ["x.md/a"], ["x.md"],
    ),
    # Links, modes, and what is no file
    Reply(
        "W5", "links wherever they lead", {}, "ln -s /etc/passwd x; ln -s ../../y y; ln -s none z",
        {"x": Link("/etc/passwd"), "y": Link("../../y"), "z": Link("none")},
    ),
    Reply("W5", "a link that leads somewhere else", {"l": Link("a")}, "ln -sfn b l", {"l": Link("b")}, ("l",)),
    Reply("W5", "a link to a folder", {**D, "l": Link("d")}, "rm l; mv d l", {"l/a": "1", "l/b": "2"}, ("d", "l")),
    Reply(
        "W5", "through a link to a folder", {**D, "l": Link("d")}, "echo 3 > l/a", {**D, "l": Link("d")}, ("l/",),
        ["d/a"],
    ),
    Reply("W5", "a pipe", {"a": "1"}, "rm a; mkfifo a p", {}, None, [], ["a", "p"]),
    Reply(
        "W6", "executable or not", {"a": "1", "b": RUN}, "chmod 700 a; chmod 644 b",
        {"a": File(b"1", True), "b": File(b"run")},
    ),
    Reply("W6", "the rest of a mode", {"a": "1", "b": RUN}, "chmod 611 a; chmod 700 b", {"a": "1", "b": RUN}),
    Reply("W6", "the rest of a mode outside", {"a": "1"}, "chmod 640 a; touch -d 2001-01-01 a", {"a": "1"}, ()),
    Reply("W6", "an empty folder", {"a": "1"}, "mkdir -p e/f; rm a; mkdir a", {}),
    # Replies without a change
    Reply("W7", "nothing done", {"a": "1"}, "true", {"a": "1"}),
    Reply("W7", "touched and written again", {"a": "1"}, "touch a; cp a b; mv b a", {"a": "1"}),
    Reply(
        "W7", "only outside", {"a": "1", "b": "2"}, "echo 3 > b; echo -n 4 > c", {"a": "1", "b": "2"}, ("a",),
        ["b"], ["c"], {"c": "4"},
    ),
    # Keys
    Reply("W9", "a content", {}, f"echo -n x{KEY}{KEY}y > a", {"a": "x[secret][secret]y"}),
    Reply("W9", "a link", {}, f"ln -s b/{KEY} a", {"a": Link("b/[secret]")}),
    Reply(
        "W9", "a name", {}, f"mkdir d-{KEY}; echo -n 1 > d-{KEY}/a; ln -s x l-{KEY}; echo -n 2 > b", {"b": "2"}, None,
        [], [f"d-{KEY}/a", f"l-{KEY}"], {f"d-{KEY}/a": "1", f"l-{KEY}": Link("x")},
    ),
    Reply("W9", "it stays executable", {"a": RUN}, f"echo -n {KEY} > a", {"a": File(b"[secret]", True)}),
    # From a folder
    Reply(
        "S8", "what is around it stays", {"a": "1", **D, "dd": "3"}, "rm *; echo -n 4 > a",
        {"a": "1", "d/a": "4", "dd": "3"}, folder="d",
    ),
    Reply(
        "S8", "names from its folder", {"a": "1", **D}, "rm *; echo -n 4 > c", {"a": "1", **D}, (), ["a", "b"], ["c"],
        {"c": "4"}, folder="d",
    ),
    Reply("S8", "a folder that was not there", {"a": "1"}, "echo -n 2 > b", {"a": "1", "d/e/b": "2"}, folder="d/e"),
]  # fmt: skip


@pytest.mark.parametrize("case", TURNS, ids=named)
async def test_what_becomes_of_a_reply(shared, tmp_path, case):
    at = await commit_of(shared, case.given, tmp_path)
    view = await shared.open(at, case.sees, case.writes, folder=case.folder)
    result = await view.do(case.do)
    assert result.exit_code == 0, result.stderr
    expected = model.View(view.model.at, case.sees, case.writes, (), case.folder, view.model.clean)
    reply = expected.end_reply(await view.look())
    assert reply.commit == tree(case.commit), "the model is wrong"
    assert (sorted(reply.put_back), sorted(reply.left_out)) == (sorted(case.put_back), sorted(case.left_out))
    assert {n: w for n, w in expected.beside.items() if not isinstance(w, Pipe)} == tree(case.beside or {})
    await view.end_reply()
    await view.close()


async def test_later_replies_find_what_earlier_ones_left(shared, tmp_path):
    """W3 and W8: the commit, and beside it what is in no commit, which is named after each reply."""
    at = await commit_of(shared, {"a": "1", "b": "2"}, tmp_path)
    view = await shared.open(at, writes=("a",))
    await view.do("echo -n 3 > a; echo -n x > note; echo -n y > note2")
    await view.end_reply()
    await view.do("cat note >> a; rm note2; echo -n 5 > b")
    assert shared.trees[await view.end_reply()] == tree({"a": "3x", "b": "2"})
    assert view.model.beside == tree({"note": "x"})
    await view.end_reply()  # Nothing was done, and `left_out` still names it, which `end_reply` compares.
    await view.close()


async def test_a_reply_in_which_nothing_ran_changes_nothing(shared, tmp_path):
    """W7 and W8: also when a file that an earlier reply left (W4) would fit into the commit to which the view has
    moved. Where that has such a file, the one of the reply is gone, also from the commits to which the view moves
    then."""
    at = await commit_of(shared, {"d": "1"}, tmp_path)
    fits = await shared.change(at, Remove(("d",)))
    to = await shared.change(fits, Write("d/x", b"2"))
    view = await shared.history.open(at, ViewSpec(sees=(), writes=("d/*",)))
    await view.exec("mkdir d; echo mine > d/x; echo built > made")
    assert (await view.commit(new_id())).left_out.first == ("d/x", "made")
    for commit, *left_out in ((fits, "d/x", "made"), (to, "made"), (fits, "made"), (to, "made")):
        await view.move(commit)
        assert await view.commit(new_id()) == Committed(commit, left_out=Names(len(left_out), tuple(left_out)))
    assert (await view.exec("[ d/x -nt made ] && cat d/x")).stdout == "2"
    await view.close()


async def test_a_view_cannot_be_of_a_folder_with_a_key_in_its_name(shared, tmp_path):
    """W9 and S8: else every file that a reply makes there would have such a name in the commit."""
    at = await commit_of(shared, {}, tmp_path)
    with pytest.raises(FileProblem, match="its name holds a key"):
        await shared.history.open(at, ViewSpec(folder=f"d-{KEY}"))


async def test_a_file_that_was_moved_and_put_back_is_two_files(shared, tmp_path):
    """W2 and W3: programs like tar and cp take two names with the same inode for one file."""
    view = await shared.open(await commit_of(shared, D, tmp_path))
    await view.do("mv d/a moved")
    await view.end_reply()
    await view.do("[ ! d/a -ef moved ] && echo -n two > moved")
    await view.end_reply()
    assert view.model.beside == tree({"moved": "two"})
    await view.close()


@pytest.mark.parametrize(("left", "evidence"), [("r", "r"), ("r", "r/x"), ("r/x", "r"), ("r/x", "r/y"), (ODD, ODD)])
async def test_evidence_counts_more_than_a_file_that_the_agent_left(shared, tmp_path, left, evidence):
    """W8."""
    at = await commit_of(shared, {"a": "1"}, tmp_path)
    view = await shared.open(at, sees=("a",), writes=("a",), evidence=(("r/", ODD),))
    name = "".join(rf"\x{byte:02x}" for byte in model.as_bytes(left))
    await view.do(f"{'mkdir r;' if '/' in left else ''} echo -n 2 > a; echo -n mine > $'{name}'")
    mine = await view.end_reply()
    assert view.model.beside == tree({left: "mine"})
    landed = await shared.change(mine, Write(evidence, b"theirs"))
    await view.move(landed)
    assert view.model.shown()[evidence] == File(b"theirs")
    # When the evidence goes, the agent's own file does not come back from under it.
    await view.move(await shared.change(landed, Remove((evidence,))))
    await view.close()


@pytest.mark.parametrize("way", ["commit", "close", "too long", "cancelled"])
async def test_a_reply_ends_with_all_that_it_started(maker, shared, tmp_path, way):
    """W10: what a reply left running changes neither the commit nor what the next reply finds, and all else goes on."""
    at = await commit_of(shared, {"d/a": "1", "b": "2"}, tmp_path)
    view, other = await shared.open(at, writes=("d/",)), await shared.open(at, writes=None)
    mark = f"left-{new_id()}"
    await other.do("while [ $SECONDS -lt 300 ]; do echo >> ticks; sleep 0.002; done > /dev/null 2>&1 &")
    for number, how in enumerate(LEFT):
        act = f": {mark}; for f in d/a d/n$((++i % 50)) b c c{number}; do echo $i > $f; done"
        await view.do(left_running(act, how) + f"until [ -s c{number} ]; do sleep 0.01; done")
    before = now = await view.look()
    async with asyncio.timeout(20):  # Otherwise this tests nothing.
        while any(before[name] == now[name] for name in map("c{}".format, range(len(LEFT)))):
            now = await view.look()
    stranger = asyncio.create_task(maker.outside(shared.history, "exec sleep 60"))
    try:
        await asyncio.sleep(0.2)
        match way:
            case "commit":
                told = await view.view.commit(new_id())
                files = await shared.history.files(told.commit)
            case "close":
                await view.close()
            case "too long":
                assert (await view.view.exec("sleep 60", timeout_s=0.5)).exit_code == 124
            case "cancelled":
                await cut_off(view.view.exec("sleep 60"), after=0.5)
        # Many looks, because one that forks without pause is easy to miss.
        looks = f"for n in {{1..30}}; do ps -e -o args; done | grep '[l]{mark[1:]}'; true"
        left = await maker.outside(shared.history, f"bash -c {shlex.quote(looks)}")
        assert not left, "a process outlived its box"
        if way != "close":
            seen = await view.look()
            await asyncio.sleep(0.3)
            assert await view.look() == seen, "a process outlived its box"
            assert {"d/a", "b"} <= seen.keys(), "the files did not stay"
        if way == "commit":
            assert await shared.history.files(told.commit) == files, "the commit went on changing"
            assert seen["b"] == File(b"2")
            assert {file.name for file in files} == {f"d/{name}" for name in model.inside(seen, "d")} | {"b"}
        more = "[ $(wc -l < ticks) -gt $n ] && echo more && break"
        goes_on = await other.do(f"n=$(wc -l < ticks); for i in {{1..50}}; do sleep 0.1; {more}; done; true")
        assert goes_on.stdout == "more\n", "a process of another view ended"
        assert not stranger.done(), "a process that belongs to no view ended"
    finally:
        await cut_off(stranger)
    await view.close()
    await other.close()


@pytest.mark.parametrize("way", ["too long", "cancelled"])
async def test_a_command_that_is_cut_off_ends_the_others_of_its_reply(shared, tmp_path, way):
    """W10. How the others end is left open, but not that they succeed."""
    view = await shared.open(await commit_of(shared, {}, tmp_path), writes=None)
    await view.do("echo 1 > a")
    other = asyncio.create_task(view.view.exec("echo 2 > b; sleep 60"))
    await view.do("until [ -s b ]; do sleep 0.05; done")
    assert (await view.view.exec("exit 124", timeout_s=60)).exit_code == 124
    await view.do("sleep 0.5")
    assert not other.done(), "a command that ends with 124 by itself was not cut off"
    slow = view.view.exec("echo 3 > c; sleep 60", timeout_s=1 if way == "too long" else None)
    if way == "too long":
        assert (await slow).exit_code == 124
    else:
        await cut_off(slow, after=1)
    with suppress(TransientError):
        assert (await asyncio.wait_for(other, 10)).exit_code != 0
    await view.do("echo 4 > d")
    assert await view.look() == tree({"a": "1\n", "b": "2\n", "c": "3\n", "d": "4\n"})
    await view.end_reply()
    await view.close()


async def test_what_was_added_and_what_is_gone(shared, tmp_path):
    """Both are a part of what changed. `end_reply` compares them too, after each reply of these tests."""
    at = await commit_of(shared, {"a": "1", "b": "2", "keep": "3"}, tmp_path / "one")
    other = await commit_of(shared, {"a": "1", "b": "2", "c": "4"}, tmp_path / "other")
    view = await shared.open(at, writes=("!keep",))

    async def names(do: str) -> tuple[tuple[str, ...], ...]:
        await view.do(do)
        told = await view.view.commit(new_id())
        return told.changed.first, told.added.first, told.deleted.first

    assert await names("mv a d; echo 5 > b; rm keep") == (("a", "b", "d"), ("d",), ("a",)), "what was put back is not"
    await view.view.move(other)
    assert await names("rm c; echo 6 > a; echo 7 > d") == (("a", "c", "d"), ("d",), ("c",)), "since the move"
    assert await names("true") == ((), (), ())
    await view.close()


async def test_a_very_long_list_of_names_is_cut(shared, tmp_path):
    view = await shared.open(await commit_of(shared, {}, tmp_path), writes=("d/",))
    await view.do("mkdir d; touch d/{1..250}; touch {1..130}")
    await view.end_reply()
    await view.close()


# Changes by the pipeline's own code


@dataclass(frozen=True)
class Changes:
    what: str
    given: Files
    changes: Sequence[Change]
    commit: Files | None
    """None if it has to raise `FileProblem`."""


L = {**D, "l": Link("d")}
CHANGES = [
    Changes("write makes the folders", {}, [Write("d/e/a", b"1")], {"d/e/a": "1"}),
    Changes("write keeps it executable", {"a": RUN}, [Write("a", b"2")], {"a": File(b"2", True)}),
    Changes("write follows a link", L, [Write("l/a", b"3")], {**L, "d/a": "3"}),
    Changes(
        "write follows a link to a file", {"a": "1", "l": Link("a")}, [Write("l", b"3")], {"a": "3", "l": Link("a")}
    ),
    Changes("write a key", {}, [Write("a", f"x{KEY}".encode())], {"a": "x[secret]"}),
    Changes("write a name with a key", {}, [Write(f"d-{KEY}/a", b"1")], None),
    Changes("write a name that is no text", {}, [Write(f"d/{ODD}", b"1")], {f"d/{ODD}": "1"}),
    Changes("write out of the folder", {}, [Write("../a", b"1")], None),
    Changes("write out through a link", {"l": Link("..")}, [Write("l/a", b"1")], None),
    Changes("write through an absolute link", {"l": Link("/tmp")}, [Write("l/a", b"1")], None),
    Changes("write below a file", {"a": "1"}, [Write("a/b", b"1")], None),
    Changes("write over a folder", D, [Write("d", b"1")], None),
    Changes("all or nothing", {"a": "1"}, [Write("b", b"1"), Write("a/b", b"1")], None),
    Changes(
        "one after the other",
        {"a": "1"},
        [Copy("a", "b"), Write("a", b"2"), Copy("a", "c")],
        {"a": "2", "b": "1", "c": "2"},
    ),
    Changes("copy a file", {"a": RUN, "b": "2"}, [Copy("a", "b")], {"a": RUN, "b": RUN}),
    Changes("copy a folder makes them equal", {**D, "e/c": "3"}, [Copy("d", "e")], {**D, "e/a": "1", "e/b": "2"}),
    Changes("copy a folder over a file", {**D, "e": "3"}, [Copy("d", "e")], {**D, "e/a": "1", "e/b": "2"}),
    Changes("copy a file over a folder", {**D, "e": "3"}, [Copy("e", "d")], {"d": "3", "e": "3"}),
    Changes("copy into itself", D, [Copy("d", "d/e")], {**D, "d/e/a": "1", "d/e/b": "2"}),
    Changes("copy everything", D, [Copy(".", "e")], {**D, "e/d/a": "1", "e/d/b": "2"}),
    Changes("copy over everything", {**D, "x": "3"}, [Copy("d", ".")], {"a": "1", "b": "2"}),
    Changes("copy a link", L, [Copy("l", "e/m")], {**L, "e/m": Link("d")}),
    Changes("copy through a link", L, [Copy("l/a", "l/c")], {**L, "d/c": "1"}),
    Changes("copy over a link", {**L, "c": "3"}, [Copy("c", "l")], {**D, "c": "3", "l": "3"}),
    Changes("copy what is not there", {"a": "1"}, [Copy("b", "c")], None),
    Changes("copy from outside", {"a": "1"}, [Copy("../a", "c")], None),
    Changes("copy below a file", {"a": "1", "b": "2"}, [Copy("b", "a/b")], None),
    Changes("remove a folder", {**D, "e": "3"}, [Remove(("d/",))], {"e": "3"}),
    Changes("remove by a pattern", {"a.md": "1", "d/b.md": "2", "c": "3"}, [Remove(("**/*.md",))], {"c": "3"}),
    Changes("remove follows no link", L, [Remove(("l/a",))], L),
    Changes("remove a link", L, [Remove(("l",))], D),
    Changes("remove nothing", {"a": "1"}, [Remove(("b",))], {"a": "1"}),
    Changes("remove everything", {**D, "a": "1"}, [Remove(None)], {}),
]


@pytest.mark.parametrize("case", CHANGES, ids=named)
async def test_what_a_change_makes(shared, tmp_path, case):
    at = await commit_of(shared, case.given, tmp_path)
    if case.commit is None:
        with pytest.raises(model.Refused):
            await shared.change(at, *case.changes)
    else:
        assert shared.trees[await shared.change(at, *case.changes)] == tree(case.commit)
    await shared.check(at)


async def test_what_comes_from_this_computer(shared, tmp_path):
    """W5, W6 and W9 for `Bring`, which makes the folder equal."""
    at = await commit_of(shared, {"d/old": "1", "e": "2"}, tmp_path / "given")
    same: Files = {"a": RUN, "f/l": Link("../../e"), "out": Link("/etc/passwd"), ODD: "3"}
    lay_out(tree(same) | tree({"k": KEY}) | {"pipe": Pipe()}, tmp_path / "brought")
    commit = await shared.change(at, Bring(tmp_path / "brought", "d"), Bring(tmp_path / "brought" / "a", "new/a"))
    brought = {f"d/{name}": what for name, what in {**same, "k": "[secret]"}.items()}
    assert shared.trees[commit] == tree({**brought, "e": "2", "new/a": RUN})
    lay_out(tree({f"k-{KEY}/a": "1"}), tmp_path / "named")
    with pytest.raises(model.Refused):
        await shared.change(at, Bring(tmp_path / "named", "d"))
    with pytest.raises(FileProblem, match=r"^k-\[secret\]/a cannot be kept"):
        await shared.history.begin(tmp_path / "named", new_id())


async def test_a_file_that_is_there_is_never_written_to(shared, tmp_path):
    """C1. On a Mac, `a` and `A` are one name, and the file that is there may be the content of a commit."""
    at = await commit_of(shared, {"A": "2"}, tmp_path)
    (there := tmp_path / "to" / "A").parent.mkdir()
    there.write_text("1")
    with pytest.raises(FileProblem, match="for the name of another file too"):
        await shared.history.fetch(at, None, there.parent)
    assert there.read_text() == "1"


async def test_a_folder_of_this_computer_may_be_a_link_to_one(shared, tmp_path):
    """Such as an item in a folder with a choice of items, or the newest version of something to read."""
    lay_out(tree({"a": "1"}), tmp_path / "folder")
    (link := tmp_path / "link").symlink_to("folder")
    first = await shared.history.begin(link, new_id())
    assert [*await shared.history.tree(first)] == ["a"]
    view = await shared.history.open(first, ViewSpec(reading={"all": link}))
    assert (await view.exec("cat /reading/all/a")).stdout == "1"
    await view.close()


# Landing


@dataclass(frozen=True)
class Lands:
    rule: str
    what: str
    base: Files
    end: Files
    onto: Files
    landed: Files | None
    """None if it has to raise `WorkspaceBusy`."""
    only: Patterns = None
    folder: str = "."


AB: Files = {"a": "1", "b": "1"}
LANDS = [
    Lands("C4", "others stay", D, {**D, "d/a": "2"}, {**D, "c": "4"}, {**D, "d/a": "2", "c": "4"}),
    Lands("C4", "a cleared folder", D, {"d/c": "3"}, {**D, "d/x": "4"}, {"d/c": "3", "d/x": "4"}),
    Lands("C4", "a removed folder", D, {}, {**D, "d/x": "4"}, {"d/x": "4"}),
    Lands("C4", "what another changed", AB, {**AB, "a": "2"}, {**AB, "b": "3"}, {"a": "2", "b": "3"}),
    Lands("C4", "what another removed", AB, {**AB, "a": "2"}, {"a": "1"}, {"a": "2"}),
    Lands("C4", "only the mode", {"a": "run"}, {"a": RUN}, {"a": "run", "b": "1"}, {"a": RUN, "b": "1"}),
    Lands("C4", "a file becomes a folder", {"a": "1"}, {"a/b": "2"}, {"a": "1", "c": "3"}, {"a/b": "2", "c": "3"}),
    Lands("C4", "a folder becomes a link", D, {"d": Link("e")}, {**D, "c": "3"}, {"d": Link("e"), "c": "3"}),
    Lands("C4", "both made the same change", {"a": "1"}, {"a": "2", "b": "3"}, {"a": "2"}, {"a": "2", "b": "3"}),
    Lands("C4", "both removed it", AB, {"b": "2"}, {"b": "1"}, {"b": "2"}),
    Lands("C4", "on its own base", {"a": "1"}, {"a": "2"}, {"a": "1"}, {"a": "2"}),
    Lands("C4", "nothing changed", {"a": "1"}, {"a": "1"}, {"b": "1"}, {"b": "1"}),
    Lands("C4", "names that are no text", {ODD: "1"}, {ODD: "2"}, {ODD: "1", "\udcfe": "3"}, {ODD: "2", "\udcfe": "3"}),
    Lands("C5", "both changed it", AB, {"a": "2", "b": "2"}, {**AB, "a": "3"}, None),
    Lands("C5", "both made it", {}, {"a": "2"}, {"a": "3"}, None),
    Lands("C5", "one changed what the other removed", {"a": "1"}, {}, {"a": "3"}, None),
    Lands("C5", "one removed what the other changed", {"a": "1"}, {"a": "2"}, {}, None),
    Lands("C5", "only the mode", {"a": "1"}, {"a": File(b"1", True)}, {"a": "2"}, None),
    Lands("C5", "a file where the other needs a folder", {}, {"a/b": "1"}, {"a": "1"}, None),
    Lands("C5", "a folder where the other has a file", {}, {"a": "1"}, {"a/b": "1"}, None),
    Lands("C5", "a replaced folder that got a new file", D, {"d": "3"}, {**D, "d/x": "4"}, None),
    Lands("A2", "some of it", AB, {"a": "2", "b": "2", "n": "3"}, {**AB, "b": "5"}, {"a": "2", "b": "5"}, ("a",)),
    Lands("A2", "nothing of it", {"a": "1"}, {"a": "2", "b": "3"}, {"a": "1"}, {"a": "1"}, ("c",)),
    Lands("A2", "scratch is no conflict", {"a": "1"}, {"a": "2", "b": "3"}, {"a": "4"}, {"a": "4", "b": "3"}, ("b",)),
    Lands("A2", "scratch that was removed", AB, {"b": "2"}, AB, {"a": "1", "b": "2"}, ("b",)),
    Lands("A2", "in a folder", {**D, "a": "1"}, {"d/a": "2", "a": "1"}, {**D, "a": "3"}, {**D, "d/a": "2", "a": "3"},
          ("a",), "d"),
]  # fmt: skip


@pytest.mark.parametrize("case", LANDS, ids=named)
async def test_what_lands(shared, tmp_path, case):
    base = await commit_of(shared, case.base, tmp_path / "base")
    lay_out(tree(case.end), tmp_path / "end")
    # A line has several commits. This one first removes everything, which must not count.
    end = await shared.change(await shared.change(base, Remove(None)), Bring(tmp_path / "end", "."))
    onto = base if case.onto == case.base else await commit_of(shared, case.onto, tmp_path / "onto")
    if case.landed is None:
        with pytest.raises(model.Busy):
            await shared.land(onto, base, end, only=case.only, folder=case.folder)
    else:
        landed = await shared.land(onto, base, end, only=case.only, folder=case.folder)
        assert shared.trees[landed] == tree(case.landed)
        await (await shared.open(landed)).close()
    await shared.check(onto)


async def test_a_long_line_lands_like_a_short_one(shared, tmp_path):
    """C4: the number of commits does not count. An implementation may join many of them into one."""
    base = await commit_of(shared, {**D, "e/a": "1", "stays": "1"}, tmp_path)
    view = await shared.open(base, writes=("d/", "e/"))
    await view.do("rm -r d e; mkdir d; echo -n 0 > d/new")
    end = await view.end_reply()
    for number in range(40):
        change = Write(f"d/{number % 7}", str(number).encode()), Remove((f"d/{(number + 3) % 7}",))
        end = await shared.change(end, *change)
    await view.move(end)
    await view.do("echo -n last > d/last")
    end = await view.end_reply()
    await view.close()
    onto = await shared.change(base, Write("d/other", b"2"), Write("stays", b"2"))
    landed = await shared.land(onto, base, end)
    assert {"d/new", "d/other", "d/last", "stays"} <= shared.trees[landed].keys()
    assert not {"d/a", "d/b", "e/a"} & shared.trees[landed].keys()
    again = await shared.land(await shared.change(base, Write("f", b"3")), base, landed)
    assert shared.trees[again] == shared.trees[landed] | tree({"f": "3"})


# Commits


async def test_a_commit_never_changes(shared, tmp_path):
    """C1: neither by what comes after it, nor by a view of it, and it can be opened again."""
    first = await commit_of(shared, L, tmp_path)
    view = await shared.open(first, writes=None)
    await view.do("echo 9 >> d/a; rm d/b; chmod +x d/a; echo new > d/c")
    second = await view.end_reply()
    await shared.change(second, Remove(None))
    await shared.change(second, Write("d/a", b"other"), Copy("d", "e"))
    await view.do("echo 9 >> d/a; rm d/c")
    await view.end_reply()
    await view.close()
    for commit in (first, second):
        await shared.check(commit)
        await (await shared.open(commit, writes=None)).close()


MAPPED = "import mmap; f = open('big', 'r+b'); m = mmap.mmap(f.fileno(), 0); m[70000:70003] = b'abc'; m.flush()"
SAME = "s" * 5000
WAYS = {
    "written over": "echo 2 > a; echo 2 > d/a",
    "written at the end": "echo 2 >> a; echo 2 >> d/a",
    "written in the middle": "echo 2 | dd of=big bs=1 seek=70000 conv=notrunc status=none",
    "written in memory": f'python3 -c "{MAPPED}"',
    "cut short": "truncate -s 1 big; : > a",
    "mode": "chmod +x a d/a; chmod -x run; chmod 600 big",
    "owner and times": "chown 1234:1234 a d; touch -d @1 a d/a d",
    "a new name": "ln a other; echo 2 >> other; ln big d/other; chmod +x d/other",
    "a name of another": "ln -f a run; echo 2 >> run",
    "through a link": "echo 2 >> l; chmod +x l",
    "moved": "mv a moved; echo 2 >> moved; mv run a; mv d e; echo 2 >> e/a",
    "one of many names": "echo 2 >> same1; chmod +x same2; rm same3; echo 2 > d/same",
}


async def test_of_a_mode_only_whether_it_is_executable_is_kept(shared, tmp_path):
    """W6, for files from this computer and for those that a reply left."""
    lay_out(tree({"a": "1", "b": RUN, "c": "2"}), tmp_path / "given")
    (tmp_path / "given" / "a").chmod(0o600)
    (tmp_path / "given" / "b").chmod(0o711)
    at = await shared.change(next(iter(shared.trees)), Bring(tmp_path / "given", "."))
    view = await shared.open(at, writes=("d", "e"))
    await view.do("echo 1 > d; chmod 604 d; echo 1 > e; chmod 4750 e; chmod 666 c")
    end = await view.end_reply()
    modes = "644 a\n755 b\n644 c\n644 d\n755 e\n"
    later = await shared.open(end)
    assert (await later.do("stat -c '%a %n' *")).stdout == modes
    await view.close()
    await later.close()
    to = tmp_path / "to"
    to.mkdir()
    await shared.history.fetch(end, None, to)
    assert "".join(f"{stat.S_IMODE(path.stat().st_mode):o} {path.name}\n" for path in sorted(to.iterdir())) == modes


def build(out: str = "out") -> str:
    """What `make` does: it compares times."""
    return f"if [ a -nt {out} ]; then cat a > {out}; fi; cat {out}"


@pytest.mark.parametrize("by", ["a reply", "a change"])
async def test_a_build_notices_that_an_older_content_is_back(shared, tmp_path, by):
    """W6, also where equal contents are kept only once."""
    view = await shared.open(await commit_of(shared, {"a": "0"}, tmp_path / "given"), writes=None)
    for content in "12":
        assert (await view.do(f"echo -n {content} > a; {build()}")).stdout == content
        await view.end_reply()
    if by == "a reply":
        await view.do("echo -n 1 > a")
        await view.end_reply()
    else:
        await view.move(await shared.change(view.commit, Write("a", b"1")))
    for each in (view, await shared.open(view.commit, writes=None)):
        assert (await each.do(build())).stdout == "1"
        await each.close()


@pytest.mark.parametrize("out", ["out", "/memory/out"])
@pytest.mark.parametrize("by", ["another view", "being put back"])
async def test_a_build_notices_what_its_view_did_not_write(shared, tmp_path, by, out):
    """W8: what it built from another content stays in the view, and may be newer than what comes."""
    at, make = await commit_of(shared, {"a": "0"}, tmp_path / "given"), f"mkdir -p /memory; {build(out)}"
    other, view = await shared.open(at, writes=None), await shared.open(at)
    await other.do("echo -n 1 > a")
    end = await other.end_reply()
    if by == "another view":
        assert (await view.do(make)).stdout == "0"
        await view.end_reply()
        await view.move(end)
        assert (await view.do(make)).stdout == "1"
    else:
        assert (await view.do(f"echo -n 5 > a; {make}")).stdout == "5"
        await view.end_reply()
        assert (await view.do(make)).stdout == "0"
    await other.close()
    await view.close()


async def test_a_build_notices_that_a_key_was_replaced(shared, tmp_path):
    """W8 and W9."""
    view = await shared.open(await commit_of(shared, {}, tmp_path / "given"), writes=None)
    make = f"mkdir -p /memory; {build('/memory/out')}"
    assert (await view.do(f"echo -n {KEY} > a; {make}")).stdout == KEY
    await view.end_reply()
    assert (await view.do(make)).stdout == "[secret]"
    await view.close()


async def test_a_file_that_stays_as_it_is_keeps_its_time(shared, tmp_path):
    """W8: so that nothing is built again without need, also when only its mode changed."""
    at = await commit_of(shared, {"a": "0"}, tmp_path / "given")
    other, view = await shared.open(at, writes=None), await shared.open(at)
    await other.do("chmod +x a; echo 1 > b")
    end = await other.end_reply()
    looks = [(await view.do("stat -c %y a")).stdout]
    for to in (at, end):
        await view.move(to)
        looks.append((await view.do("stat -c %y a")).stdout)
    assert len(set(looks)) == 1, looks
    await other.close()
    await view.close()


@pytest.mark.long
async def test_what_a_reply_does_with_a_file_reaches_no_other_commit_or_view(shared, tmp_path):
    """C1 and S4, however commits and views share what is the same in them. Each way has a folder with the same files,
    so what one does could also reach those of another."""
    many = {"same1": SAME, "same2": SAME, "same3": SAME, "d/same": SAME}
    files: Files = {"a": "1", "run": RUN, "big": "x" * 200_000, "l": Link("a"), **D, **many}
    base = await commit_of(shared, {f"{way}/{name}": what for way in WAYS for name, what in files.items()}, tmp_path)
    all_ways = "\n".join(f"(cd '{way}'; {commands})" for way, commands in WAYS.items())
    later = await shared.change(base, Write("new", b"1"))
    copied = await shared.change(base, Copy(".", "copy"), Copy("written over/a", "b"))
    view, others = await shared.open(later, writes=None), [await shared.open(each) for each in (base, later, copied)]
    commits = [base, later, copied]
    for stop in ("set -e", ""):  # The second time in files of the commit that the view just made, where some ways fail.
        done = await view.do(f"{stop}\n{all_ways}")
        assert done.exit_code == 0 or not stop, done
        for other in others:
            await other.check()
        commits.append(await view.end_reply())
        for commit in commits:
            await (await shared.open(commit)).close()
    for each in (view, *others):
        await each.check()
        await each.close()


@pytest.mark.parametrize("has_machine", [True, False])
async def test_a_commit_shares_no_file_with_this_computer(maker, shared, tmp_path, has_machine):
    """C1 and W6."""
    item = shared if has_machine else Item(await maker.make(tmp_path / "record"))
    at = next(iter(item.trees)) if has_machine else await item.begin({})
    given = tmp_path / "given"
    lay_out(tree({"a": "1", "run": RUN, "d/a": "2"}), given)
    (given / "twin").hardlink_to(given / "a")
    commit = await item.change(at, Bring(given, "x"), Bring(given / "a", "y"))
    for number, folder in enumerate([given, tmp_path / "1", tmp_path / "2"]):
        if number:
            await item.history.fetch(commit, None, folder)
            assert look_at(folder) == item.trees[commit], "somebody changed the files of a commit"
        for file in [*folder.rglob("a"), *folder.rglob("run")]:
            with file.open("r+b") as opened:
                opened.write(b"9")
            file.chmod(0o755 if number else 0o644)
    assert await item.history.read(commit, "x/twin") == b"1"
    if has_machine:
        await (await item.open(commit)).close()
    else:
        await item.history.close()


async def test_two_views_of_one_commit(shared, tmp_path):
    """S4: the files of one are not those of the other."""
    at = await commit_of(shared, {**D, "c": "3"}, tmp_path)
    views = [await shared.open(at, writes=None) for _ in range(3)]
    for number, view in enumerate(views):
        await view.do(f"echo -n {number} > d/a; echo -n {number} > new; rm c")
    for number, view in enumerate(views):
        assert shared.trees[await view.end_reply()] == tree({"d/a": str(number), "d/b": "2", "new": str(number)})
        await view.close()


async def test_the_digest_says_whether_files_are_equal(shared, tmp_path):
    """C3, for commits that came about in different ways, and for a part of them."""
    first = await commit_of(shared, {**L, ODD: "1"}, tmp_path)
    view = await shared.open(first, writes=None)
    await view.do("rm -r d; mkdir -p d empty; echo -n 2 > d/b; echo -n 1 > d/a; chmod 600 d/a; echo x > y")
    other = await view.end_reply()
    await view.do("chmod +x d/a")
    executable = await view.end_reply()
    await view.do("ln -sfn e l")
    leads_away = await view.end_reply()
    await view.close()
    same = await shared.change(other, Remove(("y",)))
    assert shared.trees[same] == shared.trees[first]
    changes = [
        Write("d/a", b"2"),
        Remove(("d/a",)),
        Remove(("l",)),
        Copy("d/a", "d/c"),
        Copy("d", "l"),
        Write("d/a", b""),
    ]
    changed = [await shared.change(first, change) for change in changes]
    for commit in (first, other, executable, leads_away, same, *changed):
        for some in (None, ("d/",), ("!d/a",)):
            await shared.check_digest(commit, some)


async def test_reading_follows_links_and_never_leaves_the_folder(shared, tmp_path):
    away = {"out": Link("../e"), "etc": Link("/etc"), "loop": Link("loop"), "none": Link("missing")}
    at = await commit_of(shared, {**L, "d/up": Link("../e"), "e": "3", "through": Link("l/up"), **away}, tmp_path)
    for name, content in {"d/a": b"1", "l/a": b"1", "l/up": b"3", "through": b"3", "e": b"3"}.items():
        assert await shared.history.read(at, name) == model.read(shared.trees[at], name) == content
    for name in ("../e", "/etc/passwd", "etc/passwd", "out", "loop", "none", "missing", "d", "l", "e/x", "l/../../e"):
        with pytest.raises(model.Refused):
            model.read(shared.trees[at], name)
        with pytest.raises(FileProblem):
            await shared.history.read(at, name)


async def test_the_files_that_patterns_cover(shared, tmp_path):
    at = await commit_of(shared, {"b.md": "1", "d/a.md": RUN, "d/x": Link("a.md"), "c": "3", ODD: "4"}, tmp_path)
    every = await shared.history.files(at)
    assert [file.name for file in every] == sorted(shared.trees[at])
    for some in (None, (), ("d/",), ("**/*.md",), ("!d/a.md",), ("*",), (ODD,)):
        assert list(await shared.history.files(at, some)) == [file for file in every if model.covers(some, file.name)]


async def test_fetching_leaves_out_links_that_lead_away(shared, tmp_path):
    files = {"d/run": RUN, "d/in": Link("e/x"), "d/e/x": "2", "d/none": Link("missing"), f"d/{ODD}": "4"}
    away = {"a": "1", "d/up": Link("../a"), "d/etc": Link("/etc/passwd"), "d/out": Link("../../a")}
    away |= {"d/whole": Link(".."), "d/e/whole": Link("..")}  # Out of `d` or to `d` itself, and never out of the top.
    at = await commit_of(shared, {**files, **away}, tmp_path / "given")
    for number, (some, folder) in enumerate([(None, "."), (None, "d"), (("e/", "in", "up"), "d"), (("!d/e/",), ".")]):
        to = tmp_path / str(number)
        to.mkdir()
        await shared.history.fetch(at, some, to, folder)
        fetched = look_at(to)
        assert fetched == model.fetch(shared.trees[at], some, folder)
        if some is None:
            whole = {name for name in fetched if name.endswith("whole")}
            assert whole == ({"d/whole", "d/e/whole"} if folder == "." else {"e/whole"})


async def test_an_item_that_goes_on_gets_the_commit_that_it_had(maker, tmp_path):
    """The rule of `begin`, and C2: what was made before is there under its ID."""
    given = tree({"a": "1", "d/b": RUN, "l": Link("a"), "k": KEY})
    item = Item(await maker.make(tmp_path / "record"))
    first = await item.begin(given)
    second = await item.change(first, Write("a", b"2"))
    await item.history.close()
    item.history = await maker.make(tmp_path / "record")
    assert await item.begin(given) == first
    assert await item.history.has([second, new_id(), first]) == [True, False, True]
    await item.check(second)
    assert await item.begin(given | tree({"a": "2"})) != first
    await item.history.close()


async def test_the_same_id_gives_the_same_answer(shared, tmp_path):
    """F6, for each operation that makes a commit, one after the other and at once."""
    history = shared.history
    at = await commit_of(shared, {"a": "1", "b": "2"}, tmp_path)
    landed, turned, unchanged = (new_id() for _ in range(3))
    changed = await shared.change(at, Copy(".", "x"), Write("a", b"2"))
    onto = await shared.change(at, Write("c", b"3"))
    answers = await asyncio.gather(*(history.land(onto, at, changed, landed) for _ in range(3)))
    assert answers == [await history.land(onto, at, changed, landed)] * 3
    assert (answers[0].commit, answers[0].changed.count) == (landed, 3)
    view = await history.open(at, ViewSpec(writes=("a",)))
    await view.exec("echo -n 5 > a; echo -n 6 > b; echo -n 7 > c")
    answers = await asyncio.gather(*(view.commit(turned) for _ in range(3)))
    assert answers == [await view.commit(turned)] * 3
    assert (answers[0].changed.first, answers[0].put_back.first, answers[0].left_out.first) == (("a",), ("b",), ("c",))
    # A reply that changed nothing has an answer too.
    nothing = await view.commit(unchanged)
    assert (nothing.commit, await view.commit(unchanged)) == (turned, nothing)
    shared.trees[turned] = tree({"a": "5", "b": "2"})
    await shared.check(turned)
    await view.close()


async def test_another_operation_with_a_used_id_does_not_change_the_commit(shared, tmp_path):
    """C1 and C2."""
    at = await commit_of(shared, {"a": "1"}, tmp_path)
    changes = Write("b", b"1"), Write("a", b"2"), Remove(("a",))
    onto, one, other = [await shared.change(at, each) for each in changes]
    id = await shared.land(onto, at, one)
    await asyncio.gather(shared.history.land(onto, at, other, id), return_exceptions=True)
    await shared.check(id)


async def test_what_was_made_before_the_machine_goes_over_to_it(maker, tmp_path):
    """N4: commits from somewhere else keep their IDs, and land and open like all others."""
    item = Item(await maker.make(tmp_path / "record"))
    base = await item.begin(tree(L))
    one = await item.change(base, Write("d/one", b"1"), Remove(("d/a",)))
    two = await item.change(base, Write("two", b"2"))
    first = await item.land(one, base, two)
    view = await item.open(two, writes=None)  # Only now it has to run something.
    await view.do("echo -n 3 > three; rm d/b")
    late = await item.land(first, base, await view.end_reply())
    assert item.trees[late] == tree({"d/one": "1", "two": "2", "three": "3", "l": Link("d")})
    for commit in list(item.trees):
        await item.check(commit)
        await (await item.open(commit)).close()
    await view.close()
    await item.history.close()


async def test_what_lies_at_reading(shared, tmp_path):
    """S6."""
    at = await commit_of(shared, {"a": "1", "d/x": "2"}, tmp_path / "given")
    lay_out(tree({"y": "3"}), tmp_path / "here")
    reading = {"corpus": tmp_path / "here", "version": Reading(at, "d"), "all": Reading(at)}
    show = "cat /reading/corpus/y /reading/version/x /reading/all/d/x"
    one, two = [await shared.open(at, reading=reading) for _ in range(2)]
    assert (await one.do(show)).stdout == "322"
    await one.do("echo -n 9 > /reading/corpus/y; echo -n 9 > /reading/version/x; echo -n 9 > /reading/all/d/x")
    later = await shared.open(at, reading=reading)
    assert [(await view.do(show)).stdout for view in (two, later)] == ["322", "322"]
    assert (tmp_path / "here" / "y").read_text() == "3"
    await shared.check(at)
    for view in (one, two, later):
        await view.close()


# When something breaks


async def test_work_goes_on_while_the_commits_go_over_to_a_machine(maker, tmp_path):
    """F7: a commit that is made meanwhile is not left behind, and one that is asked for is found."""
    item = Item(await maker.make(tmp_path / "record"))
    base = await item.begin(tree({f"d/{number}": f"{number}" * 100 for number in range(300)}))
    opening = asyncio.create_task(item.open(base, writes=None))

    async def work(name: str) -> CommitId:
        at = base
        while not opening.done():
            at = await item.change(at, Write(name, new_id().encode()))
            await item.check(at)
            await asyncio.sleep(0.02)
        return at

    for at in [base, *await asyncio.gather(*(work(name) for name in "abc"))]:
        await (await item.open(at)).close()
    await (await opening).close()
    await item.history.close()


@pytest.mark.long
async def test_a_commit_is_there_as_a_whole_or_not_at_all(maker, tmp_path):
    """F1 and F6: what works for the history is killed in the middle, and it goes on by itself."""
    item = Item(await maker.make(tmp_path / "record"))
    at = await item.begin(tree({f"d/{number}": "x" * 1000 for number in range(300)}))
    view = await item.open(at, writes=None)
    for number in range(6):
        work = asyncio.create_task(_a_round(item, view, number))
        for _ in range(3):
            await asyncio.sleep(0.05)
            await maker.crash(item.history)
        await work
    for commit in list(item.trees):
        await item.check(commit)
    await view.close()
    await item.history.close()


async def _a_round(item: Item, view: View, number: int) -> None:
    before = view.commit
    await view.do(f"for n in {{1..200}}; do echo {number} > d/$n; done")
    end = await view.end_reply()
    onto = await item.change(before, Copy("d", f"copy{number}"), Write("n", str(number).encode()))
    await view.move(await item.land(onto, before, end))


@pytest.mark.long
async def test_a_new_machine_has_what_the_last_save_held(maker, tmp_path):
    """F1, F4 and F7."""
    losses = asyncio.Queue()
    item = Item(await maker.make(tmp_path / "record", on_lost=losses.put_nowait))
    first = await item.begin(tree({"a": "1"}))
    made_here = await item.change(first, Write("b", b"2"))
    view = await item.open(made_here, writes=None)
    for number in range(5):
        await view.do(f"echo {number} > n{number}")
        await view.end_reply()
    await item.change(view.commit, Write("b", b"3"))
    waiting = [asyncio.create_task(view.view.exec("sleep 60"))]
    await asyncio.sleep(0.2)
    save_began = await maker.lose(item.history)
    waiting += [asyncio.create_task(view.view.commit(new_id()))]
    await asyncio.wait_for(losses.get(), 60)
    waiting += [asyncio.create_task(item.history.read(view.commit, "a"))]
    done, _ = await asyncio.wait(waiting, timeout=1)
    assert not done, f"F4: a call on a lost machine gave an answer: {done}"
    waiting[0].cancel()  # The others are carried to their end, so they hear only of the closing.
    await asyncio.wait_for(item.history.close(), 30)
    ended = await asyncio.wait_for(asyncio.gather(*waiting, return_exceptions=True), 10)
    assert all(isinstance(each, asyncio.CancelledError) for each in ended), ended
    assert losses.empty(), "a loss is told once"

    item.history = await maker.make(tmp_path / "record")
    assert await item.begin(tree({"a": "1"})) == first
    here = dict(zip(item.trees, await item.history.has(list(item.trees)), strict=True))
    assert here[first] and here[made_here], "F7: what was made on this computer is gone"
    assert all(here[commit] for commit, at in item.seen.items() if at < save_began), "F1: a saved commit is gone"
    for commit in (commit for commit, is_there in here.items() if is_there):
        await item.check(commit)
        again = await item.open(commit, writes=None)
        await again.do("echo -n more > more")
        await again.end_reply()
        await again.close()
    await item.history.close()


async def test_a_machine_that_is_lost_at_once_takes_nothing_with_it(maker, tmp_path):
    """F7: no save has them yet."""
    item = Item(await maker.make(tmp_path / "record"))
    made = [await item.begin(tree(D))]
    made += [await item.change(made[0], Write("c", b"3")), await item.change(made[0], Remove(("d/a",)))]
    await item.open(made[1])
    await maker.lose(item.history)
    await item.history.close()
    item.history = await maker.make(tmp_path / "record")
    assert all(await item.history.has(made))
    for commit in made:
        await item.check(commit)
        await (await item.open(commit)).close()
    await item.history.close()


async def test_every_commit_gets_into_a_save(maker, tmp_path):
    """F2: also one that was made while another save was running."""
    item = Item(await maker.make(tmp_path / "record"))
    view = await item.open(await item.begin(tree({"a": "1"})), writes=None)
    await view.do("echo 1 > b")
    at = await view.end_reply()
    for number in range(20):  # Without a look at what came of them, so that they come fast.
        before, at = at, await change(item.history, at, Write(f"n{number}", b"1"))
        item.trees[at] = item.trees[before] | tree({f"n{number}": "1"})
    await item.history.close()
    made, item.history = list(item.trees), await maker.make(tmp_path / "record")
    assert all(await item.history.has(made))
    for commit in made:
        await item.check(commit)
    await item.history.close()


# A system of its own.


async def test_two_views_share_no_part_of_their_systems(maker, shared, tmp_path):
    """S4."""
    at = await commit_of(shared, {"a": "1"}, tmp_path)
    one, two = await shared.open(at, writes=None, env={"MINE": "one"}), await shared.open(at, writes=None)
    serve = "python3 -m http.server 8123 > /dev/null 2>&1 & sleep 1"
    reach = "(exec 3<>/dev/tcp/127.0.0.1/8123) 2> /dev/null && echo open; true"
    places = "/tmp/of-one /usr/of-one /memory/of-one /dev/shm/of-one"
    await one.do(f"mkdir -p /memory; touch {places}; sleep 1234 > /dev/null 2>&1 & {serve}")
    assert (await one.do(reach)).stdout == "open\n"
    look = f"ls {places}; echo $MINE; grep -lzx '123[4]' /proc/[0-9]*/cmdline; grep -az ^MINE= /proc/[0-9]*/environ"
    assert (await two.do(f"({look}) 2> /dev/null; {reach}")).stdout == "\n"
    assert (await two.do(f"{serve}; {reach}")).stdout == "open\n", "the port of one is taken in the other"
    await one.close()
    await two.close()


async def test_a_view_keeps_its_system_until_it_is_closed(maker, shared, tmp_path):
    """S5 and W8, and nothing of it is in a commit or in the next view."""
    view = await shared.open(await commit_of(shared, {"a": "1"}, tmp_path), writes=None)
    places = "/tmp/of-one /usr/local/bin/of-one /memory/of-one"
    await view.do(f"mkdir -p /memory; touch {places}; echo 2 > a")
    await view.end_reply()
    await view.move(await shared.change(view.commit, Write("b", b"1")))
    assert (await view.do(f"ls {places} | wc -l")).stdout.strip() == "3"
    await view.end_reply()
    await view.close()
    later = await shared.open(view.commit)
    assert (await later.do(f"ls {places} 2> /dev/null | wc -l")).stdout.strip() == "0"
    await later.close()


async def test_work_leaves_nothing_behind_that_a_view_sees(maker, shared, tmp_path):
    """S10: of all that came to the machine outside of the workspace, the next view sees no more than the first one."""
    at = await commit_of(shared, {"a": "1"}, tmp_path)
    await (await shared.open(at)).close()  # The machine is ready now.
    since = (await maker.outside(shared.history, "sleep 1; date +%s")).strip()
    # If the machine is this computer, other tests come and go in most of its folders, and Python writes to its own.
    is_here = await maker.outside(shared.history, f"ls -d {tmp_path} 2> /dev/null; true")
    where = "/usr /etc /opt -maxdepth 1" if is_here else "/"
    look = f"find {where} -xdev -path '/workspace/*' -prune -o -newerct @{since} -print | sort"

    async def seen() -> list[str]:
        view = await shared.open(at)
        try:
            return (await view.do(look)).stdout.splitlines()
        finally:
            await view.close()

    first = await seen()
    view = await shared.open(at, writes=None)
    for number in range(3):
        await view.do(f"echo {number} | tee a /tmp/{number} /usr/{number}")
        end = await view.end_reply()
        await shared.land(await shared.change(end, Write("b", b"1")), end, end)
    await view.close()
    assert await seen() == first


async def test_the_commands_of_one_reply_meet(maker, shared, tmp_path):
    """S7."""
    view = await shared.open(await commit_of(shared, {"a": "1"}, tmp_path), writes=None)
    slow = asyncio.create_task(view.do("echo $$ > /tmp/number; sleep 60; echo late"))
    await asyncio.sleep(1)
    await view.do("python3 -m http.server 8124 > /dev/null 2>&1 & sleep 1")
    assert (await view.do("(exec 3<>/dev/tcp/127.0.0.1/8124) && echo open")).stdout == "open\n"
    await view.do("kill -9 $(cat /tmp/number)")
    assert (await asyncio.wait_for(slow, 20)).stdout == ""
    await view.close()


async def test_sockets_and_devices_never_get_into_a_commit(maker, shared, tmp_path):
    """W5. An overlay marks a removed file with a device of the numbers 0 and 0, so one could be taken for the other."""
    view = await shared.open(await commit_of(shared, {"a": "1", "b": "2"}, tmp_path), writes=("b", "n", "s"))
    socket = "import socket; socket.socket(socket.AF_UNIX).bind('s')"
    await view.do(f'python3 -c "{socket}"; rm b; for n in b n; do mknod $n c 0 0 || mknod $n c 1 3; done')
    odd = (await view.do(r"find . ! -type f ! -type d ! -type l -printf '%P\n' | sort")).stdout.split()
    told = await view.view.commit(new_id())
    assert [file.name for file in await shared.history.files(told.commit)] == ["a"]
    assert (told.changed.first, told.put_back.first, list(told.left_out.first)) == (("b",), (), odd)
    assert "s" in odd
    await view.close()
