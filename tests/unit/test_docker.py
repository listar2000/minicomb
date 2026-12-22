"""What the Docker provider does with Docker's answers. A script stands in for the `docker` command."""

import io
import os
import tarfile
from pathlib import Path

import pytest

from minicomb.errors import FileProblem, MinicombError, TransientError
from minicomb.protocols import SandboxSpec
from minicomb.sandboxes.docker import DockerProvider, DockerSandbox


@pytest.fixture
def docker(tmp_path, monkeypatch):
    """Call it with the lines of a bash script that answers `docker "$@"`."""

    def answer(script: str) -> None:
        command = tmp_path / "bin/docker"
        command.parent.mkdir()
        command.write_text(f"#!/bin/bash\n{script}\n")
        command.chmod(0o755)
        monkeypatch.setenv("PATH", f"{command.parent}:{os.environ['PATH']}")

    return answer


def member(name: str, kind: bytes = tarfile.REGTYPE, link: str = "") -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type, info.linkname, info.mode = kind, link, 0o755
    info.size = len(b"cuckoo") if kind == tarfile.REGTYPE else 0
    return info


@pytest.mark.parametrize(
    "members",
    [
        [member("../egg.txt")],
        [member("{outside}/egg.txt")],
        [member("nest", tarfile.SYMTYPE, "{outside}"), member("nest/egg.txt")],
        [member("nest", tarfile.SYMTYPE, "{outside}"), member("nest", tarfile.DIRTYPE), member("nest/egg.txt")],
        [member("egg.txt", tarfile.SYMTYPE, "{outside}/robin.txt"), member("egg.txt")],
        [member("egg.txt", tarfile.LNKTYPE, "{outside}/robin.txt")],
        [member("egg.txt", tarfile.LNKTYPE, "../outside/robin.txt")],
    ],
    ids=["parent", "absolute", "through a link", "link, then folder", "link, then file", "hard link", "hard link up"],
)
async def test_a_download_reads_and_writes_nothing_outside_its_folder(docker, tmp_path, members):
    outside, target = tmp_path / "outside", tmp_path / "target"
    outside.mkdir()
    (outside / "robin.txt").write_text("robin")
    with tarfile.open(tmp_path / "answer.tar", "w") as tar:
        for info in members:
            info.name, info.linkname = (text.format(outside=outside) for text in (info.name, info.linkname))
            tar.addfile(info, io.BytesIO(b"cuckoo"))
    docker(f"cat '{tmp_path}/answer.tar'")

    with pytest.raises((MinicombError, OSError)):
        await DockerSandbox("nest", SandboxSpec()).download("/workspace", target)
    assert {path.name: path.read_text() for path in outside.iterdir()} == {"robin.txt": "robin"}
    assert not (tmp_path / "egg.txt").exists()
    assert not any(path.is_file() for path in target.iterdir() if not path.is_symlink())


FETCHING = "failed to resolve source metadata for docker.io/library/finch:1: "


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        (
            "Cannot connect to the Docker daemon at unix:///run/docker.sock. Is the docker daemon running?",
            TransientError,
        ),
        (
            'Error response from daemon: Get "https://registry.example/v2/": net/http: TLS handshake timeout',
            TransientError,
        ),
        ("toomanyrequests: You have reached your pull rate limit.", TransientError),
        ("Error response from daemon: manifest for finch:1 not found: manifest unknown", MinicombError),
        ("permission denied while trying to connect to the Docker daemon socket", MinicombError),
    ],
)
async def test_an_image_is_fetched_again_only_when_that_may_help(docker, said, expected):
    docker(f"echo '{said}' >&2; exit 1")
    with pytest.raises(MinicombError) as caught:
        await DockerProvider().create(SandboxSpec(image="finch:1"))
    assert type(caught.value) is expected
    assert said in str(caught.value)


@pytest.mark.parametrize(
    ("log", "expected"),
    [
        (f"ERROR: failed to solve: {FETCHING}dial tcp: i/o timeout", TransientError),
        (f"ERROR: failed to solve: {FETCHING}not found", FileProblem),
        ('ERROR: failed to solve: process "timeout 9 make" did not complete successfully: exit code: 2', FileProblem),
        ("ERROR: connection refused\nERROR: failed to solve: dockerfile parse error on line 2", FileProblem),
        ("The command 'timeout 9 make' returned a non-zero code: 2", FileProblem),
    ],
)
async def test_a_build_that_fails_is_a_problem_unless_docker_could_not_fetch_something(
    docker, tmp_path: Path, log, expected
):
    (tmp_path / "log").write_text(log)
    docker(f"cat '{tmp_path}/log' >&2; exit 1")
    with pytest.raises(MinicombError) as caught:
        await DockerProvider().create(SandboxSpec(build=tmp_path))
    assert type(caught.value) is expected


async def test_a_secret_does_not_show_in_the_list_of_processes(docker, tmp_path):
    docker(f"echo \"$@\" > '{tmp_path}/arguments'; cat; env")
    sandbox = DockerSandbox("nest", SandboxSpec(env={"SONG": "chirp"}))
    result = await sandbox.exec("sing", env={"KEY": "warble"}, stdin="trill\n")
    assert all(secret in result.stdout for secret in ("chirp", "warble", "trill")), "Docker got them another way"

    arguments = (tmp_path / "arguments").read_text()
    assert "sing" in arguments
    assert not any(secret in arguments for secret in ("chirp", "warble", "trill"))
