"""What the Docker provider does with Docker's answers. A script stands in for the `docker` command."""

import asyncio
import os
import time
from pathlib import Path

import pytest

from minicomb.errors import FileProblem, MinicombError, SandboxEnded, SaveGone, SettingsError, TransientError
from minicomb.plugins.sandboxes.docker import DockerProvider, DockerSandbox
from minicomb.protocols import ExecResult, SandboxSpec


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


async def test_docker_has_to_answer_before_a_run_and_may_restart_later(docker, tmp_path):
    docker(f"[[ ! -e '{tmp_path}/off' ]] && echo 4")
    provider, spec = DockerProvider(), SandboxSpec(image="nest")
    await provider.check(spec)
    (tmp_path / "off").touch()
    await provider.check(spec)
    provider = DockerProvider()
    with pytest.raises(SettingsError):
        await provider.check(spec)
    (tmp_path / "off").unlink()
    with pytest.raises(SettingsError):  # What it once said counts for the whole run.
        await provider.check(spec)


async def test_two_items_that_need_docker_at_once_ask_it_once(docker, tmp_path):
    docker(f"mkdir '{tmp_path}/asked' && echo 4")
    provider, spec = DockerProvider(), SandboxSpec(image="nest")
    await asyncio.gather(provider.check(spec), provider.check(spec))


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


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("Error response from daemon: get minicomb-1: no such volume", SaveGone),
        ("Error response from daemon: get minicomb-1: error looking up volume plugin x: no such volume", MinicombError),
        ("Error response from daemon: get minicomb-1: no such volume driver", MinicombError),
        ("permission denied while trying to connect to the docker API at unix:///var/run/docker.sock", MinicombError),
        ("Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is it running?", TransientError),
    ],
)
async def test_a_save_is_gone_only_if_docker_says_so_of_its_volume(docker, said, expected):
    """Otherwise all calls of the item would be made and paid for again."""
    docker(f"[[ $1 != volume ]] || {{ echo '{said}' >&2; exit 1; }}")
    with pytest.raises(MinicombError) as caught:
        await DockerProvider().create(SandboxSpec(image="nest", saved="minicomb-1:/mc", kept="/mc"))
    assert type(caught.value) is expected


@pytest.mark.parametrize("label", ["", "false"])
async def test_a_volume_that_lost_its_label_is_refused_and_not_replaced(docker, tmp_path, label):
    """Somebody may have brought it back from a backup. As a save that is gone, it would be removed."""
    docker(f"echo $1 $2 >> '{tmp_path}/calls'; [[ $1 != volume ]] || echo '{label}'")
    saved = f"minicomb-{'0' * 32}:/mc"
    with pytest.raises(MinicombError, match=r"0 lacks the label minicomb\.save") as caught:
        await DockerProvider().create(SandboxSpec(image="nest", saved=saved, kept="/mc"))
    assert type(caught.value) is MinicombError
    await DockerProvider().forget(saved)
    calls = (tmp_path / "calls").read_text()
    assert "volume rm" not in calls and "run" not in calls


async def test_a_setup_that_fails_may_work_later_and_leaves_no_image(docker, tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    docker(f"""
        cd '{images}'
        case "$1 $2" in
            "build --tag") [[ ! -e $4/minicomb-setup.sh ]] || {{ bash $4/minicomb-setup.sh; exit 1; }}; touch "$3" ;;
            "image rm") rm "${{@:3}}" ;;
        esac
    """)
    with pytest.raises(TransientError, match="no such bird: dodo"):
        await DockerProvider().create(SandboxSpec(build=tmp_path, setup="echo no such bird: dodo\n"))
    assert not list(images.iterdir())


async def test_a_container_that_cannot_be_used_is_removed(docker, tmp_path):
    docker(f"echo $1 | tee -a '{tmp_path}/calls'; [[ $1 != exec ]] || {{ echo 'no bash' >&2; exit 1; }}")
    with pytest.raises(MinicombError, match="no bash"):
        await DockerProvider().create(SandboxSpec(image="nest"))
    assert "rm" in (tmp_path / "calls").read_text().split()


async def test_a_sandbox_leaves_the_image_of_another_with_the_same_setup(docker, tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    docker(f"""
        cd '{images}'
        case "$1 $2" in
            "build --tag") touch "$3" ;;
            "image rm") rm "${{@:3}}" ;;
        esac
    """)
    spec = SandboxSpec(image="nest", setup="echo wren > /bird")
    first, second = await asyncio.gather(*(DockerProvider().create(spec) for _ in range(2)))
    assert len(list(images.iterdir())) == 2
    await first.stop()
    assert len(list(images.iterdir())) == 1
    await DockerProvider().stop(second.id)  # As when a run goes on that was killed.
    assert not list(images.iterdir())


RUN_HERE = """
[[ $1 == exec ]] || { echo true; exit; }
while [[ $1 != bash ]]; do shift; done
exec "$@"
"""
"""Runs a command for a container as a process of this machine, and says that the container is running."""


async def test_neither_a_command_nor_a_secret_shows_in_the_list_of_processes(docker, tmp_path):
    docker(f"echo \"$*\" >> '{tmp_path}/arguments'\n{RUN_HERE}")
    sandbox = DockerSandbox("nest", SandboxSpec(env={"SONG": "chirp"}))
    command = "echo $SONG $KEY; cat; ps -ww -o args= -p $$; : whistle"
    result = await sandbox.exec(command, env={"KEY": "warble"}, stdin="trill\n")
    given, in_container = result.stdout.split("trill\n")
    assert given == "chirp warble\n"
    # A command that is listed also ends itself when it runs `pkill -f` with a word of its own.
    for shown in (in_container, (tmp_path / "arguments").read_text()):
        assert "bash -c" in shown
        assert not any(word in shown for word in ("chirp", "warble", "whistle"))


async def test_no_container_is_left_however_often_creating_it_is_cancelled(docker, tmp_path):
    container = tmp_path / "container"
    # Docker goes on making a container when the `docker` command that asked for it is killed.
    docker(f"""
        case $1 in
            run)
                set -m
                (touch '{container}.starting'; sleep 0.3; touch '{container}') &> /dev/null &
                wait ;;
            ps) echo it ;;
            rm) rm '{container}' 2> /dev/null || {{ echo 'No such container' >&2; exit 1; }} ;;
        esac
    """)
    creating = asyncio.create_task(DockerProvider().create(SandboxSpec(image="nest")))
    while not Path(f"{container}.starting").exists():
        await asyncio.sleep(0.01)
    for _ in range(3):
        creating.cancel()
        await asyncio.sleep(0.02)
    with pytest.raises(asyncio.CancelledError):
        await creating
    await asyncio.sleep(0.4)
    assert not container.exists()


@pytest.mark.parametrize("how", ["timeout", "cancel"])
async def test_a_command_that_is_cut_off_ends_with_all_else_in_the_container(docker, tmp_path, how):
    docker(f"""
        echo "$1" >> '{tmp_path}/calls'
        [[ $1 != exec ]] || {{ echo wren; echo robin >&2; exec sleep 60; }}
    """)
    sandbox, said = DockerSandbox("nest", SandboxSpec()), asyncio.Event()
    if how == "timeout":
        assert await sandbox.exec("sing", timeout_s=1) == ExecResult(124, "wren\n", "robin\n")
    else:
        running = asyncio.create_task(sandbox.exec("sing", on_output=lambda _: said.set()))
        await said.wait()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    assert (tmp_path / "calls").read_text().split() == ["exec", "restart"]


async def test_nobody_meets_a_container_in_the_middle_of_a_restart(docker, tmp_path):
    docker(f"""
        case $1 in
            exec) until [[ -e '{tmp_path}/restarting' ]]; do sleep 0.02; done; exit 137 ;;
            restart) mkdir '{tmp_path}/restarting' && sleep 0.3 && rmdir '{tmp_path}/restarting' ;;
            container) [[ ! -e '{tmp_path}/restarting' ]] && echo true || echo false ;;
        esac
    """)
    sandbox = DockerSandbox("nest", SandboxSpec())
    limits = (0.2, 0.2, None)
    results = await asyncio.gather(*(sandbox.exec("sing", timeout_s=limit) for limit in limits))
    assert [result.exit_code for result in results] == [124, 124, 137], "it has not ended, and it restarts once a time"


async def test_an_upload_that_is_cancelled_deletes_nothing_afterwards(docker, tmp_path):
    docker(f"[[ $1 != exec ]] || {{ touch '{tmp_path}/begun'; sleep 0.3; touch '{tmp_path}/ended'; }}")
    (tmp_path / "source").mkdir()
    uploading = asyncio.create_task(DockerSandbox("nest", SandboxSpec()).upload(tmp_path / "source", "/workspace"))
    while not (tmp_path / "begun").exists():
        await asyncio.sleep(0.01)
    uploading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await uploading
    assert (tmp_path / "ended").exists()


@pytest.mark.parametrize("failing", ["exec", "cp"])
@pytest.mark.parametrize(("running", "expected"), [("false", SandboxEnded), ("true", MinicombError)])
async def test_a_copy_cut_off_by_the_end_of_the_sandbox_may_work_in_another(
    docker, tmp_path, failing, running, expected
):
    # Docker may give no more than the exit code of a process that was killed, or miss what is already removed.
    said = "Could not find the file /workspace/." if running == "false" and failing == "cp" else ""
    docker(f"[[ $1 != {failing} ]] || {{ echo '{said}' >&2; exit 137; }}; [[ $1 != container ]] || echo {running}")
    sandbox = DockerSandbox("nest", SandboxSpec())
    copies = [sandbox.upload(tmp_path, "/workspace")]
    if failing == "cp":
        copies.append(sandbox.download("/workspace", tmp_path / "target"))
    for copy in copies:
        with pytest.raises(MinicombError) as caught:
            await copy
        assert type(caught.value) is expected


async def test_docker_ends_and_removes_a_container_without_minicomb(docker, tmp_path):
    docker(f"[[ $1 != run ]] || echo \"$*\" > '{tmp_path}/run'")
    before = time.time()
    await DockerProvider().create(SandboxSpec(image="nest", lifetime_s=77))
    told, ends_at = (tmp_path / "run").read_text().rsplit(maxsplit=1)
    assert " --rm " in told
    assert told.endswith("exec sleep $(($0 - $(date +%s)))")
    assert before + 77 <= int(ends_at) <= time.time() + 78, "a time, which a restart does not change"


@pytest.mark.parametrize("env", [{"MY-BIRD": "wren"}, {"UID": "7"}, {"SONG": "x" * 200_000}])
async def test_a_variable_that_would_not_arrive_as_given_is_refused(docker, env):
    docker(RUN_HERE)
    with pytest.raises(ValueError, match=next(iter(env))):
        await DockerSandbox("nest", SandboxSpec()).exec("env", env=env)
