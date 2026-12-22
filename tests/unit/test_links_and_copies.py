"""What the core suite leaves open about a `Workspace`: links inside it, copies that overlap, and odd files."""

import os

import pytest

from minicomb import FileProblem, Workspace
from tests.support.world import read_files, write_files


def is_executable(ws, name):
    return bool((ws.path / name).stat().st_mode & 0o111)


def test_a_link_counts_as_a_file_only_when_it_leads_to_one_inside(tmp_path):
    write_files(tmp_path, {"outside.md": "Outside.", "ws/birds/wren.md": "Wren."})
    ws = Workspace(tmp_path / "ws")
    links = {"best.md": "birds/wren.md", "all": "birds", "gone.md": "birds/none.md", "out.md": "../outside.md"}
    for name, target in links.items():
        (ws.path / name).symlink_to(target)

    assert ws.files() == ["best.md", "birds/wren.md"]
    assert set(ws.hashes("*.md")) == {"best.md"}
    assert ws.exists("all/wren.md") and ws.read("all/wren.md") == "Wren."
    assert not ws.exists("all/")

    adopted = Workspace(tmp_path / "adopted")
    adopted.adopt(ws)
    ws.copy(".", "backup")
    for copy in [ws.fork(), ws.at("backup"), adopted]:
        assert {name: os.readlink(copy.path / name) for name in links} == links

    ws.remove("best.md")
    assert ws.read("birds/wren.md") == "Wren.", "removing a link leaves what it leads to"


def test_a_file_that_a_pattern_names_is_adopted_with_its_content(tmp_path):
    write_files(tmp_path, {"best/drafts/v2.md": "Best.", "ws/drafts/v2.md": "Older.", "ws/drafts/v1.md": "Oldest."})
    ws, best = Workspace(tmp_path / "ws"), Workspace(tmp_path / "best")
    (best.path / "draft.md").symlink_to("drafts/v2.md")
    (best.path / "all").symlink_to("drafts")
    (ws.path / "draft.md").symlink_to("drafts/v1.md")
    (ws.path / "all").symlink_to("drafts")

    ws.adopt(best, "draft.md")
    assert {name: ws.read(name) for name in ws.files()} == {
        "draft.md": "Best.",
        "drafts/v1.md": "Oldest.",
        "drafts/v2.md": "Older.",
    }

    ws.adopt(best, "**", "all/v2.md")
    assert {name: ws.read(name) for name in ws.files()} == {"draft.md": "Best.", "drafts/v2.md": "Best."}


@pytest.mark.parametrize("target", ["drafts/v1.md", "drafts", "nowhere", "../outside", "notes"])
def test_a_link_gives_way_to_a_folder_that_is_adopted(tmp_path, target):
    write_files(tmp_path, {"outside/one.md": "Outside.", "ws/drafts/v1.md": "Draft.", "other/notes/one.md": "New."})
    ws = Workspace(tmp_path / "ws")
    (ws.path / "notes").symlink_to(target)

    ws.adopt(Workspace(tmp_path / "other"), "notes/")

    assert {name: ws.read(name) for name in ws.files()} == {"drafts/v1.md": "Draft.", "notes/one.md": "New."}
    assert read_files(tmp_path / "outside") == {"one.md": "Outside."}


def test_adopt_refuses_two_files_that_links_make_one(tmp_path):
    write_files(tmp_path, {"ws/pics/one.png": "1", "other/pics/one.png": "2", "other/photos/one.png": "3"})
    ws, other = Workspace(tmp_path / "ws"), Workspace(tmp_path / "other")
    (ws.path / "images").symlink_to("pics")
    (other.path / "images").symlink_to("photos")

    with pytest.raises(FileProblem):
        ws.adopt(other, "images/one.png", "pics/one.png")


def test_the_executable_bit_and_empty_folders_are_copied(tmp_path):
    ws = Workspace(tmp_path / "ws")
    ws.write("tools/count.sh", "ls | wc -l")
    (ws.path / "tools/count.sh").chmod(0o755)
    (ws.path / "nests").mkdir()

    ws.copy("tools", "more")
    ws.copy("tools/count.sh", "count.sh")
    some, whole = Workspace(tmp_path / "some"), Workspace(tmp_path / "whole")
    some.adopt(ws, "tools/")
    whole.adopt(ws)

    assert is_executable(ws, "more/count.sh") and is_executable(ws, "count.sh")
    assert is_executable(some, "tools/count.sh") and is_executable(whole, "tools/count.sh")
    assert (whole.path / "nests").is_dir()


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda ws: ws.copy("best", "best"), {"best/page.md": "Best.", "page.md": "Old."}),
        (lambda ws: ws.copy("best", "."), {"page.md": "Best."}),
        (
            lambda ws: ws.copy(".", "best/all"),
            {
                "best/page.md": "Best.",
                "page.md": "Old.",
                "best/all/best/page.md": "Best.",
                "best/all/page.md": "Old.",
            },
        ),
        (lambda ws: ws.adopt(ws), {"best/page.md": "Best.", "page.md": "Old."}),
        (lambda ws: ws.adopt(ws.at("best")), {"page.md": "Best."}),
        (lambda ws: ws.adopt(ws.at("best"), "**/*.md"), {"page.md": "Best."}),
        (lambda ws: ws.adopt(ws.at("missing")), {}),
    ],
)
def test_a_folder_can_be_copied_over_or_into_itself(tmp_path, change, expected):
    write_files(tmp_path, {"best/page.md": "Best.", "page.md": "Old."})
    change(Workspace(tmp_path))
    assert read_files(tmp_path) == expected


def test_a_folder_that_an_agent_replaced_by_a_link_is_not_followed(tmp_path):
    write_files(tmp_path, {"outside/secret.txt": "Outside.", "ws/task/mine.txt": "Mine."})
    ws = Workspace(tmp_path / "ws")
    task = ws.at("task")
    ws.remove("task/")
    (ws.path / "task").symlink_to(tmp_path / "outside")

    for use in [
        lambda: task.path,
        lambda: task.read("secret.txt"),
        lambda: task.write("secret.txt", "Changed."),
        lambda: task.files(),
        lambda: task.remove("**"),
        lambda: task.fork(),
    ]:
        with pytest.raises(FileProblem):
            use()
    assert read_files(tmp_path / "outside") == {"secret.txt": "Outside."}


def test_only_stars_are_special_in_a_pattern(tmp_path):
    names = ["app/[slug]/page.md", "app/s/page.md", "what?.md", "whats.md"]
    write_files(tmp_path, dict.fromkeys(names, ""))
    ws = Workspace(tmp_path)

    assert ws.files("app/[slug]/") == ["app/[slug]/page.md"]
    assert ws.files("what?.md") == ["what?.md"]
    assert ws.files("./whats.md", "app//s/") == ["app/s/page.md", "whats.md"]
    assert ws.files("**.md") == names


@pytest.mark.parametrize(
    "use",
    [
        lambda ws: ws.read("pipe"),
        lambda ws: ws.write("pipe", "x"),
        lambda ws: ws.copy("pipe", "copied"),
        lambda ws: ws.write("loop", "x"),
        lambda ws: ws.write("loop/more/x", "x"),
        lambda ws: ws.read("notes"),
        lambda ws: ws.write("notes", "x"),
        lambda ws: ws.write("page.md/more.md", "x"),
        lambda ws: ws.copy("notes", "page.md/notes"),
        lambda ws: ws.read("no\0name"),
        lambda ws: ws.json("deep.json"),
    ],
)
def test_what_an_agent_left_in_the_way_is_a_file_problem(tmp_path, use):
    write_files(tmp_path, {"page.md": "Page.", "notes/one.md": "One.", "deep.json": "[" * 100_000})
    os.mkfifo(tmp_path / "pipe")
    (tmp_path / "loop").symlink_to("loop")
    ws = Workspace(tmp_path)

    with pytest.raises(FileProblem):
        use(ws)
    assert ws.fork().files() == ["deep.json", "notes/one.md", "page.md"]
