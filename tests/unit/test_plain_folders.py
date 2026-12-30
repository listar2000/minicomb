"""What agents leave in a folder of this computer: links that lead elsewhere, pipes, and names that are no text."""

import hashlib
import os

import pytest

from minicomb.errors import FileProblem
from minicomb.folders import content_of, copy_folder, files_and_links, find, new_folder, remove_links_out, scratch


@pytest.fixture
def left(tmp_path):
    """The folder of an agent, with a file beside it that is not the agent's."""
    folder = tmp_path / "left"
    (folder / "d/empty").mkdir(parents=True)
    (tmp_path / "secret").write_text("secret")
    (folder / "d/run").write_text("run")
    (folder / "d/run").chmod(0o700)
    (folder / "d/plain").write_text("plain")
    (folder / "d/plain").chmod(0o604)
    (folder / os.fsdecode(b"\xff")).write_text("odd")
    (folder / "a\nb").write_text("odd")
    for name, target in {
        "in": "d/run",
        "folder": "d",
        "out": "../secret",
        "far": str(tmp_path / "secret"),
        "gone": "nowhere",
        "loop": "loop",
        "through": "out",
        "d/up": "../..",
    }.items():
        (folder / name).symlink_to(target)
    os.mkfifo(folder / "d/pipe")
    return folder


FILES = ["a\nb", "d/plain", "d/run", "d/up", "far", "folder", "gone", "in", "loop", "out", "through", "\udcff"]


def test_files_and_links_are_listed_for_what_they_are(left):
    assert files_and_links(left) == FILES
    assert files_and_links(left / "nowhere") == []


def test_a_copy_has_the_same_links_and_nothing_from_behind_them(left, tmp_path):
    copy = tmp_path / "copy"
    copy_folder(left, copy)
    assert files_and_links(copy) == FILES
    assert [content_of(copy / name) for name in FILES] == [content_of(left / name) for name in FILES]
    assert (copy / "d/empty").is_dir()
    assert os.readlink(copy / "d/up") == "../.."


def test_a_link_has_the_hash_of_where_it_leads(left):
    assert content_of(left / "out") == (9, f"link {hashlib.sha256(b'../secret').hexdigest()}", False, "../secret")
    assert content_of(left / "d/run") == (3, hashlib.sha256(b"run").hexdigest(), True, None)
    assert not content_of(left / "d/plain").executable, "only the owner counts"


@pytest.mark.parametrize("name", ["in", "folder/run", "d/up/left/in", "d/../d/run", "folder/../in"])
def test_only_where_a_name_ends_counts(left, name):
    assert find(left, ".", name) == left / "d/run"


@pytest.mark.parametrize(
    ("folder", "name"),
    [
        (".", "out"),
        (".", "far"),
        (".", "through"),
        (".", "d/up/secret"),
        (".", "../secret"),
        (".", "loop"),
        (".", "gone"),
        (".", "d/pipe"),
        (".", "d/missing"),
        (".", "no\0name"),
        ("d", "up"),
        ("d", "../folder/../out"),
    ],
)
def test_nothing_else_is_found(left, folder, name):
    with pytest.raises(FileProblem):
        find(left, folder, name)


def test_links_that_lead_out_can_be_removed(left):
    remove_links_out(left)
    assert files_and_links(left) == [name for name in FILES if name not in ("d/up", "far", "out", "through")]


def test_new_folders_are_made_where_the_call_wants_them(tmp_path):
    token = scratch.set(tmp_path)
    try:
        assert {new_folder().parent for _ in range(3)} == {tmp_path}
        assert len(list(tmp_path.iterdir())) == 3
    finally:
        scratch.reset(token)
    assert new_folder().parent != tmp_path
