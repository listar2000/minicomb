"""Folders as tar files."""

import io
import os

from minicomb.archive import pack, unpack


def test_a_file_with_two_names_arrives_as_two_files(tmp_path):
    (tmp_path / "from" / "d").mkdir(parents=True)
    (tmp_path / "from" / "a").write_text("same")
    os.link(tmp_path / "from" / "a", tmp_path / "from" / "d" / "b")
    archive = io.BytesIO()
    pack(tmp_path / "from", archive)
    unpack(archive, tmp_path / "to")
    (tmp_path / "to" / "a").write_text("changed")
    assert (tmp_path / "to" / "d" / "b").read_text() == "same"
