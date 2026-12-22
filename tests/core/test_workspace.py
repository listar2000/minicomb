"""The `Workspace` object: reading, writing, patterns, forks, and names that leave the folder."""

import hashlib
from contextlib import suppress

import pytest

from minicomb import FileProblem, Workspace
from tests.support.world import read_files, write_files


def test_files_are_read_back_as_they_were_written(tmp_path):
    ws = Workspace(tmp_path)

    ws.write("notes/day one.md", "Größe: 3 µm\n")
    ws.write("data.bin", b"\x00\xff")
    ws.write_json("facts.json", {"size": [1, None]})

    assert ws.read("notes/day one.md") == "Größe: 3 µm\n"
    assert ws.read_bytes("data.bin") == b"\x00\xff"
    assert ws.json("facts.json") == {"size": [1, None]}
    assert (tmp_path / "notes" / "day one.md").exists()


def test_a_file_that_is_missing_or_unreadable_is_a_file_problem_that_names_it(tmp_path):
    ws = Workspace(tmp_path)
    ws.write("latin.txt", b"\xe9t\xe9")
    ws.write("broken.json", '{"size": ')

    for read, name in [
        (ws.read, "missing.md"),
        (ws.read_bytes, "missing.bin"),
        (ws.json, "missing.json"),
        (ws.read, "latin.txt"),
        (ws.json, "broken.json"),
    ]:
        with pytest.raises(FileProblem, match=name):
            read(name)


def test_a_pattern_is_a_file_a_folder_or_a_glob(tmp_path):
    names = [".hidden", "data/a.csv", "data/deep/b.csv", "data/deep/c.txt", "database.csv", "top.csv"]
    write_files(tmp_path, {name: name for name in names} | {"data/empty/x": ""})
    (tmp_path / "data/empty/x").unlink()
    ws = Workspace(tmp_path)

    assert ws.files() == names
    assert ws.files("top.csv", "missing.csv") == ["top.csv"]
    assert ws.files("data/") == ["data/a.csv", "data/deep/b.csv", "data/deep/c.txt"]
    assert ws.files("*.csv") == ["database.csv", "top.csv"]
    assert ws.files("data/*") == ["data/a.csv"]
    assert ws.files("**/*.csv") == ["data/a.csv", "data/deep/b.csv", "database.csv", "top.csv"]
    assert ws.exists("data/**/*.txt")
    assert not ws.exists("data/empty/")
    assert ws.hashes("data/*") == {"data/a.csv": hashlib.sha256(b"data/a.csv").hexdigest()}

    ws.remove("**/*.csv")
    ws.remove("no/such/folder/")
    assert ws.files() == [".hidden", "data/deep/c.txt"]
    ws.remove("data/deep/c.txt")
    assert not (tmp_path / "data/deep").exists(), "a folder this empties goes too"


def test_at_shows_the_same_files_from_a_subfolder(tmp_path):
    ws = Workspace(tmp_path)
    ws.write("task/tests/one.sh", "true")
    ws.write("other.md", "Not in task.")

    task = ws.at("task")
    task.write("task.toml", "x = 1")
    ws.write("task/tests/two.sh", "false")

    assert ws.read("task/task.toml") == "x = 1"
    assert task.files() == ["task.toml", "tests/one.sh", "tests/two.sh"]
    assert task.at("tests").read("two.sh") == "false"


def test_a_fork_is_a_separate_copy(tmp_path):
    write_files(tmp_path / "ws", {"run.sh": "echo hi", "notes.md": "Old."})
    (tmp_path / "ws/run.sh").chmod(0o755)
    ws = Workspace(tmp_path / "ws")

    fork = ws.fork()
    fork.write("notes.md", "New.")
    ws.write("later.md", "Only here.")

    assert ws.read("notes.md") == "Old."
    assert fork.files() == ["notes.md", "run.sh"]
    assert (fork.path / "run.sh").stat().st_mode & 0o111, "a fork keeps file modes"


def test_adopt_makes_the_matching_files_equal_and_leaves_the_rest(tmp_path):
    ws = Workspace(tmp_path)
    write_files(tmp_path, {"notes/old.md": "Old.", "notes/both.md": "Here.", "draft.md": "Mine."})
    fork = ws.fork()
    fork.remove("notes/old.md")
    fork.write("notes/both.md", "There.")
    fork.write("notes/new.md", "New.")
    fork.write("draft.md", "Theirs.")

    ws.adopt(fork, "notes/")
    assert read_files(ws.path) == {"notes/both.md": "There.", "notes/new.md": "New.", "draft.md": "Mine."}

    fork.remove("notes/")
    ws.adopt(fork)
    assert read_files(ws.path) == {"draft.md": "Theirs."}


def test_copy_replaces_what_is_there(tmp_path):
    write_files(tmp_path / "elsewhere", {"a.txt": "A", "deep/b.txt": "B"})
    ws = Workspace(tmp_path / "ws")
    write_files(ws.path, {"first/one.txt": "1", "second/stale.txt": "?"})

    ws.copy("first", "second")
    ws.copy("first/one.txt", "third/two.txt")
    ws.copy(tmp_path / "elsewhere", "first")

    assert read_files(ws.path) == {
        "first/a.txt": "A",
        "first/deep/b.txt": "B",
        "second/one.txt": "1",
        "third/two.txt": "1",
    }


def test_a_name_that_leaves_the_folder_is_refused(tmp_path):
    write_files(tmp_path, {"secret.txt": "outside", "ws/inside.txt": "inside"})
    ws = Workspace(tmp_path / "ws")

    for name in ["../secret.txt", "deep/../../secret.txt", str(tmp_path / "secret.txt")]:
        for use in [
            ws.read,
            lambda name: ws.write(name, "changed"),
            lambda name: ws.copy(name, "copied.txt"),
            lambda name: ws.copy("inside.txt", name),
            lambda name: ws.at(name).files(),
        ]:
            with pytest.raises(FileProblem):
                use(name)

    assert read_files(tmp_path) == {"secret.txt": "outside", "ws/inside.txt": "inside"}


def test_a_link_that_leaves_the_folder_is_never_followed(tmp_path):
    write_files(tmp_path, {"outside/secret.txt": "outside", "ws/real.txt": "inside"})
    ws = Workspace(tmp_path / "ws")
    (ws.path / "good").symlink_to("real.txt")
    (ws.path / "file").symlink_to(tmp_path / "outside/secret.txt")
    (ws.path / "folder").symlink_to(tmp_path / "outside")

    assert ws.read("good") == "inside"
    for name in ["file", "folder/secret.txt"]:
        with pytest.raises(FileProblem):
            ws.read(name)
        with pytest.raises(FileProblem):
            ws.write(name, "changed")
        with pytest.raises(FileProblem):
            ws.write_json(name, "changed")
        with pytest.raises(FileProblem):
            ws.copy(name, "copied.txt")
        with pytest.raises(FileProblem):
            ws.fork().read(name)
    assert (tmp_path / "outside/secret.txt").read_text() == "outside"


def adopt_real_files(ws, pattern):
    real = Workspace(ws.path.parent / "real")
    write_files(real.path, {"file": "changed", "folder/secret.txt": "changed"})
    ws.adopt(real, pattern)


def adopt_the_links(ws, pattern):
    other = Workspace(ws.path.parent / "other")
    write_files(other.path, {"folder/mine.txt": "mine"})
    other.adopt(ws, pattern)
    copied = [path for path in other.path.rglob("*") if path.is_file() and not path.is_symlink()]
    assert "outside" not in [path.read_text() for path in copied]


def list_files(ws, pattern):
    assert "folder/secret.txt" not in ws.files(pattern)
    assert not (pattern.startswith("folder/") and ws.exists(pattern))


def use_at(ws, folder):
    seen = ws.at(folder)
    with suppress(FileProblem):
        assert "secret.txt" not in seen.files()
    with suppress(FileProblem):
        assert seen.read("secret.txt") != "outside"
    seen.write("secret.txt", "changed")


@pytest.mark.parametrize(
    "use",
    [
        lambda ws, pattern: ws.copy("real.txt", pattern),
        lambda ws, pattern: ws.remove(pattern),
        lambda ws, pattern: ws.adopt(Workspace(ws.path.parent / "empty"), pattern),
        adopt_real_files,
        adopt_the_links,
        list_files,
        use_at,
    ],
    ids=["copy-to", "remove", "adopt-nothing", "adopt-files", "adopt-links", "list", "at"],
)
def test_nothing_behind_a_link_that_leaves_the_folder_is_shown_or_changed(tmp_path, use):
    for number, pattern in enumerate(["file", "folder", "folder/", "folder/secret.txt", "folder/*", "**/*.txt"]):
        top = tmp_path / str(number)
        write_files(top, {"outside/secret.txt": "outside", "ws/real.txt": "inside"})
        (top / "empty").mkdir()
        (top / "ws/file").symlink_to(top / "outside/secret.txt")
        (top / "ws/folder").symlink_to(top / "outside")

        with suppress(FileProblem):  # it may refuse the name, or take the link for what it is
            use(Workspace(top / "ws"), pattern)

        assert read_files(top / "outside") == {"secret.txt": "outside"}, pattern
