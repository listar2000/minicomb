"""What agents leave in a folder of this computer: links that lead elsewhere, and pipes."""

import os
from pathlib import Path

import pytest

from minicomb.errors import FileProblem
from minicomb.folders import files_and_links, find, remove_links_out
from tests.support.world import write_files


@pytest.fixture
def left(tmp_path):
    """The folder of an agent, with a file beside it that is not the agent's."""
    folder = tmp_path / "left"
    links = {"in": "page.md", "out": "../secret", "far": f"{tmp_path}/secret", "through": "out", "d/up": "../.."}
    write_files(tmp_path, {"secret": "secret", "left/page.md": "Page."})
    write_files(folder, {name: Path(target) for name, target in links.items()})
    os.mkfifo(folder / "d/pipe")
    return folder


@pytest.mark.parametrize(("folder", "name"), [(".", "through"), (".", "d/pipe"), (".", "no\0name"), ("d", "up")])
def test_what_is_no_file_of_the_folder_is_not_found(left, folder, name):
    with pytest.raises(FileProblem):
        find(left, folder, name)


def test_links_that_lead_out_can_be_removed(left):
    remove_links_out(left)
    assert files_and_links(left) == ["in", "page.md"]
