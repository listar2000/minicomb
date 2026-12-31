"""The `Workspace` object: reading, writing, patterns, commands, versions, forks, and names that leave the folder."""

import hashlib
from contextlib import suppress
from pathlib import Path

import pytest

from minicomb import FileProblem
from tests.support.world import read_files, write_files


async def test_files_are_read_back_as_they_were_written(world):
    async def use(ws):
        await ws.write("notes/day one.md", "Größe: 3 µm\n")
        await ws.write("data.bin", b"\x00\xff")
        await ws.write_json("facts.json", {"size": [1, None]})

        assert await ws.read("notes/day one.md") == "Größe: 3 µm\n"
        assert await ws.read_bytes("data.bin") == b"\x00\xff"
        assert await ws.json("facts.json") == {"size": [1, None]}

    item = await world.in_step(use)

    assert item.files["notes/day one.md"] == "Größe: 3 µm\n"


async def test_a_file_that_is_missing_or_unreadable_is_a_file_problem_that_names_it(world):
    async def use(ws):
        for read, name in [
            (ws.read, "missing.md"),
            (ws.read_bytes, "missing.bin"),
            (ws.json, "missing.json"),
            (ws.copy, "missing/"),
            (ws.read, "latin.txt"),
            (ws.json, "broken.json"),
        ]:
            with pytest.raises(FileProblem, match=name.rstrip("/")):
                await (read(name, "copied") if read == ws.copy else read(name))

    await world.in_step(use, {"latin.txt": b"\xe9t\xe9", "broken.json": '{"size": '})


async def test_a_pattern_is_a_file_a_folder_or_a_glob(world):
    names = [".hidden", "data/a.csv", "data/deep/b.csv", "data/deep/c.txt", "database.csv", "top.csv"]

    async def use(ws):
        assert await ws.files() == names
        assert await ws.files("top.csv", "missing.csv") == ["top.csv"]
        for folder in ("data", "data/"):
            assert await ws.files(folder) == ["data/a.csv", "data/deep/b.csv", "data/deep/c.txt"]
        assert await ws.files("*.csv") == ["database.csv", "top.csv"]
        assert await ws.files("data/*") == ["data/a.csv"]
        assert await ws.files("*/") == ["data/a.csv", "data/deep/b.csv", "data/deep/c.txt"]
        assert await ws.files("*/", "!*/*/") == ["data/a.csv"]
        assert await ws.files("**/*.csv") == ["data/a.csv", "data/deep/b.csv", "database.csv", "top.csv"]
        assert await ws.files("**/*.csv", "!data/deep/") == ["data/a.csv", "database.csv", "top.csv"]
        assert await ws.files("!data/") == [".hidden", "database.csv", "top.csv"]
        assert await ws.exists("data/**/*.txt")
        assert await ws.hashes("data/*") == {"data/a.csv": hashlib.sha256(b"data/a.csv").hexdigest()}

        await ws.remove("**/*.csv")
        await ws.remove("no/such/folder/")
        assert await ws.files() == [".hidden", "data/deep/c.txt"]
        await ws.remove("data/deep/c.txt")
        assert not await ws.exists("data/"), "a folder with no files in it does not count"

    await world.in_step(use, {name: name for name in names})


async def test_at_shows_the_same_files_from_a_subfolder(world):
    async def use(ws):
        task = ws.at("task")
        await task.write("task.toml", "x = 1")
        await ws.write("task/tests/two.sh", "false")

        assert await ws.read("task/task.toml") == "x = 1"
        assert await task.files() == ["task.toml", "tests/one.sh", "tests/two.sh"]
        assert await task.at("tests").read("two.sh") == "false"

    await world.in_step(use, {"task/tests/one.sh": "true", "other.md": "Not in task."})


async def test_a_fork_is_a_separate_copy(world):
    async def use(ws):
        await ws.run("chmod +x run.sh", writes="run.sh")
        fork = ws.fork()
        await fork.write("notes.md", "New.")
        await ws.write("later.md", "Only here.")

        assert await ws.read("notes.md") == "Old."
        assert await fork.files() == ["notes.md", "run.sh"]
        assert (await fork.run("./run.sh")).stdout == "hi\n", "a fork keeps which files can be run"

    item = await world.in_step(use, {"run.sh": "#!/bin/sh\necho hi", "notes.md": "Old."})

    assert item.files["notes.md"] == "Old.", "nothing in a fork reaches the workspace"


async def test_a_version_never_changes_and_leads_back(world):
    async def use(ws):
        before = ws.version
        await ws.write("task/new.md", "New.")
        await ws.write("task/both.md", "Changed.")
        await ws.write("log.md", "What we tried.")
        await ws.remove("task/old.md")

        assert await before.files() == ["task/both.md", "task/old.md"]
        assert await before.at("task").read("both.md") == "Here."
        await ws.copy("task", of=before)
        assert read_files(await ws.fetch()) == {
            "log.md": "What we tried.",
            "task/both.md": "Here.",
            "task/old.md": "Old.",
        }

        fork = before.fork()
        await fork.write("task/both.md", "In a fork.")
        assert await before.read("task/both.md") == "Here."

    await world.in_step(use, {"task/both.md": "Here.", "task/old.md": "Old."})


async def test_copy_replaces_what_is_there(world, tmp_path):
    write_files(tmp_path / "elsewhere", {"a.txt": "A", "deep/b.txt": "B"})

    async def use(ws):
        fork = ws.fork()
        await fork.write("notes/new.md", "New.")

        await ws.copy("first", "second")
        await ws.copy("first/one.txt", "third/two.txt")
        await ws.copy(tmp_path / "elsewhere", "first")
        await ws.copy(tmp_path / "elsewhere/a.txt")
        await ws.copy("notes", of=fork)
        assert read_files(await ws.fetch()) == {
            "a.txt": "A",
            "first/a.txt": "A",
            "first/deep/b.txt": "B",
            "notes/new.md": "New.",
            "notes/old.md": "Old.",
            "second/one.txt": "1",
            "third/two.txt": "1",
        }

        await ws.copy(".", of=fork)
        assert await ws.files() == await fork.files()
        for missing in ({"source": "nowhere"}, {"source": tmp_path / "nowhere"}, {"source": "a.txt", "of": fork}):
            with pytest.raises(FileProblem):
                await ws.copy(**missing, to="notes")
        assert await ws.files() == await fork.files(), "what is there stays, if there is nothing to copy"

    await world.in_step(use, {"first/one.txt": "1", "second/stale.txt": "?", "notes/old.md": "Old."})


async def test_fetch_gives_python_real_files_of_its_own(world):
    async def use(ws):
        folder = await ws.fetch("data/")
        assert read_files(folder) == {"data/prices.csv": "1,2"}

        (folder / "data/prices.csv").write_text("changed")
        (folder / "chart.svg").write_text("<svg/>")
        await ws.copy(folder / "chart.svg", "images/chart.svg")
        assert await ws.read("data/prices.csv") == "1,2"
        assert read_files(await ws.at("data").fetch()) == {"prices.csv": "1,2"}

    item = await world.in_step(use, {"data/prices.csv": "1,2", "other.md": "Other."})

    assert item.files == {"data/prices.csv": "1,2", "images/chart.svg": "<svg/>", "other.md": "Other."}


async def test_a_command_sees_the_folder_and_keeps_only_what_it_says(world):
    async def use(ws):
        script = "cat b.txt; echo $SIZE > made/size.txt; echo Changed. | tee a.txt > new.txt; rm b.txt; exit 3"
        ran = await ws.run(f"mkdir made; {script}", writes="made/", env={"SIZE": "9"})
        assert (ran.exit_code, ran.stdout) == (3, "B"), "a command that fails is a result, not an error"
        assert ran.changed == ("made/size.txt",)
        assert ran.put_back == ("a.txt", "b.txt")
        assert ran.left_out == ("new.txt",)

        assert (await ws.at("made").run("ls", sees="*.txt")).stdout == "size.txt\n"
        assert (await ws.run("ls", sees="a.txt", writes="made/")).stdout == "a.txt\nmade\n"
        assert (await ws.run("sleep 5", timeout_s=0.1)).exit_code == 124

        ran = await ws.run("echo B > a.txt; echo C > c.txt")
        assert (ran.changed, ran.put_back, ran.left_out) == ((), ("a.txt",), ("c.txt",)), "nothing is kept unsaid"

    item = await world.in_step(use, {"a.txt": "A", "b.txt": "B"})

    assert item.files == {"a.txt": "A", "b.txt": "B", "made/size.txt": "9\n"}


async def test_a_name_that_leaves_the_folder_is_refused(world, tmp_path):
    write_files(tmp_path, {"secret.txt": "outside"})

    async def use(ws):
        for name in ["../secret.txt", "deep/../../secret.txt", str(tmp_path / "secret.txt")]:
            for read in [
                lambda name: ws.read(name),
                lambda name: ws.write(name, "changed"),
                lambda name: ws.copy(name, "copied.txt"),
                lambda name: ws.copy("inside.txt", name),
                lambda name: ws.at(name).files(),
            ]:
                with pytest.raises(FileProblem):
                    await read(name)
            for match in [
                lambda pattern: ws.files(pattern),
                lambda pattern: ws.remove(pattern),
                lambda pattern: ws.fetch(pattern),
                lambda pattern: ws.run("true", writes=pattern),
            ]:
                with pytest.raises(ValueError, match="leads out"):
                    await match(name)

    item = await world.in_step(use, {"inside.txt": "inside"})

    assert item.files == {"inside.txt": "inside"}
    assert (tmp_path / "secret.txt").read_text() == "outside"


async def test_a_link_that_leaves_the_folder_is_never_followed(world, tmp_path):
    write_files(tmp_path, {"outside/secret.txt": "outside"})
    links = {"good": Path("real.txt"), "file": tmp_path / "outside/secret.txt", "folder": tmp_path / "outside"}

    async def use(ws):
        assert await ws.read("good") == "inside"
        for name in ["file", "folder/secret.txt"]:
            for attempt in [ws.read(name), ws.write(name, "changed"), ws.write_json(name, 1), ws.fork().read(name)]:
                with pytest.raises(FileProblem):
                    await attempt
            with suppress(FileProblem):  # The link itself may be copied, but not what it leads to.
                await ws.copy(name, "copied.txt")
            with pytest.raises(FileProblem):
                await ws.read("copied.txt")
        assert read_files(await ws.fetch()) == {"good": "inside", "real.txt": "inside"}

    item = await world.in_step(use, {"real.txt": "inside", **links})

    assert "outside" not in item.files.values(), "neither does it reach what the item delivers"
    assert (tmp_path / "outside/secret.txt").read_text() == "outside"


async def copy_real_files(ws, name):
    real = ws.fork()
    await real.remove("f*")
    await real.write("file", "changed")
    await real.write("folder/secret.txt", "changed")
    await ws.copy(name, of=real)


async def copy_the_links(ws, name):
    await ws.copy(name, "copied")
    assert "outside" not in read_files(await ws.fetch()).values()


async def list_files(ws, name):
    assert not [found for found in await ws.files(name) if found.startswith("folder/")]
    assert not await ws.exists("folder/secret.txt")


async def use_at(ws, name):
    with suppress(FileProblem):
        assert "secret.txt" not in await ws.at(name).files()
    with suppress(FileProblem):
        assert await ws.at(name).read("secret.txt") != "outside"
    await ws.at(name).write("secret.txt", "changed")


@pytest.mark.parametrize(
    "use",
    [
        lambda ws, name: ws.copy("real.txt", name),
        lambda ws, name: ws.write(name, "changed"),
        lambda ws, name: ws.remove(name),
        copy_real_files,
        copy_the_links,
        list_files,
        use_at,
    ],
    ids=["copy-to", "write", "remove", "copy-files", "copy-links", "list", "at"],
)
async def test_nothing_behind_a_link_that_leaves_the_folder_is_shown_or_changed(world, tmp_path, use):
    outside = tmp_path / "outside"
    write_files(outside, {"secret.txt": "outside"})

    async def use_each_name(ws):
        for name in ["file", "folder", "folder/", "folder/secret.txt", "folder/*", "**/*.txt"]:
            with suppress(FileProblem, ValueError):  # It may refuse the name, or take the link for what it is.
                await use(ws.fork(), name)
            assert read_files(outside) == {"secret.txt": "outside"}, name

    await world.in_step(use_each_name, {"real.txt": "inside", "file": outside / "secret.txt", "folder": outside})
