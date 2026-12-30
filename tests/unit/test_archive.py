"""Folders as tar files."""

import io
import os
import tarfile
from contextlib import suppress

import pytest

from minicomb.archive import pack, unpack
from minicomb.errors import MinicombError


def test_a_file_with_two_names_arrives_as_two_files(tmp_path):
    (tmp_path / "from" / "d").mkdir(parents=True)
    (tmp_path / "from" / "a").write_text("same")
    os.link(tmp_path / "from" / "a", tmp_path / "from" / "d" / "b")
    archive = io.BytesIO()
    pack(tmp_path / "from", archive)
    unpack(archive, tmp_path / "to")
    (tmp_path / "to" / "a").write_text("changed")
    assert (tmp_path / "to" / "d" / "b").read_text() == "same"


def member(name: str, kind: bytes = tarfile.REGTYPE, link: str = "") -> tarfile.TarInfo:
    made = tarfile.TarInfo(name)
    made.type, made.linkname, made.mode = kind, link, 0o755
    return made


@pytest.mark.parametrize(
    "members",
    [
        [member("../outside/new")],
        [member("OUTSIDE/new")],
        [member("link", tarfile.SYMTYPE, "OUTSIDE"), member("link/new")],
        [member("link", tarfile.SYMTYPE, "OUTSIDE"), member("link", tarfile.DIRTYPE), member("link/new")],
        [member("link", tarfile.SYMTYPE, "OUTSIDE/new"), member("link")],
        [member("link", tarfile.SYMTYPE, "OUTSIDE"), member("link/new", tarfile.SYMTYPE, "x")],
        [member("a", tarfile.SYMTYPE, "OUTSIDE"), member("b", tarfile.LNKTYPE, "a"), member("b/new")],
        [member("copy", tarfile.LNKTYPE, "OUTSIDE/secret")],
        [member("copy", tarfile.LNKTYPE, "../outside/secret")],
    ],
    ids=[
        "parent", "absolute", "through a link", "link, then folder", "link, then file", "link in a link", "second name",
        "hard link", "hard link to a parent",
    ],
)  # fmt: skip
def test_nothing_is_read_or_written_outside_the_folder(tmp_path, members):
    outside, target, archive = tmp_path / "outside", tmp_path / "target", io.BytesIO()
    outside.mkdir()
    (outside / "secret").write_text("secret")
    target.symlink_to(outside)
    with tarfile.open(fileobj=archive, mode="w") as tar:
        for each in members:
            name, link = (text.replace("OUTSIDE", str(outside)) for text in (each.name, each.linkname))
            tar.addfile(each.replace(name=name, linkname=link))

    with suppress(MinicombError, FileExistsError):
        unpack(archive, target)

    assert [path.name for path in outside.iterdir()] == ["secret"]
    assert not any(path.is_file() and "secret" in path.read_text() for path in target.iterdir())
