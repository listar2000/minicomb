"""The sandboxes of the tests share this computer with everything else on it. These tests hold them to their boxes."""

import asyncio
import fcntl
import os
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

import pytest

from minicomb.protocols import SandboxSpec
from tests.support import box
from tests.support.fakes import FakeSandbox

pytestmark = pytest.mark.skipif(not box.IS_POSSIBLE, reason="a program that is left behind needs a box, as on Linux")

ROOT = Path(__file__).parents[2]
LEAVE = "exec 9> lock; flock 9; setsid env -i sleep 60 < /dev/null > /dev/null 2>&1 &"
"""Leaves a program behind that holds a lock as long as it runs, and that has no session or variable of the command."""


@pytest.fixture
def outside():
    """A program that has nothing to do with minicomb. It has to survive the test."""
    program = subprocess.Popen(["sleep", "60"], start_new_session=True)
    yield
    assert program.poll() is None, "a program outside was ended"
    program.kill()
    program.wait()


def is_held(lock) -> bool:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    return False


async def cancel(sandbox: FakeSandbox) -> None:
    with suppress(TimeoutError):
        await asyncio.wait_for(sandbox.exec("sleep 60"), 0.1)


async def cancel_at_once(sandbox: FakeSandbox) -> None:
    """Cancel commands that asyncio is still starting, although they already run and have started another program."""
    for steps in range(1, 5):
        command = asyncio.create_task(sandbox.exec("sleep 60 & wait"))
        for _ in range(steps):
            await asyncio.sleep(0)
        time.sleep(0.05)
        command.cancel()
        await asyncio.wait([command], timeout=5)
        assert command.cancelled(), "it waits for what the command has started"


async def kill_all(sandbox: FakeSandbox) -> None:
    await sandbox.exec("kill -KILL -1")
    await sandbox.exec("while grep -qs sleep /proc/[0-9]*/comm; do sleep 0.01; done")  # Linux may still be ending it.


@pytest.mark.parametrize(
    "end",
    [
        FakeSandbox.restart,
        FakeSandbox.stop,
        lambda sandbox: sandbox.exec("sleep 60", timeout_s=0.1),
        cancel,
        cancel_at_once,
        kill_all,
    ],
    ids=["restart", "stop", "timeout", "cancel", "cancel at once", "kill"],
)
async def test_the_end_of_a_sandbox_ends_all_that_it_left_behind_and_nothing_else(end, tmp_path, outside):
    sandboxes, locks = [], []
    for name in ("one", "two"):
        folder = tmp_path / name
        folder.mkdir()
        sandboxes.append(FakeSandbox(SandboxSpec(), folder))
        assert (await sandboxes[-1].exec(LEAVE)).exit_code == 0
        locks.append((folder / "lock").open())
    sandbox, neighbour = sandboxes
    assert [is_held(lock) for lock in locks] == [True, True]

    await end(sandbox)

    assert [is_held(lock) for lock in locks] == [False, True]
    if not sandbox.stopped:
        assert (await sandbox.exec("ls")).stdout == "lock\n", "the files stay, and it can go on"
    await neighbour.stop()


async def test_a_command_ends_although_a_program_that_it_left_behind_holds_its_output(tmp_path):
    sandbox = FakeSandbox(SandboxSpec(), tmp_path)

    result = await sandbox.exec("(sleep 0.5; echo late) & echo now")

    assert result.stdout == "now\n", "a real sandbox may lose what comes later"
    await sandbox.stop()


def test_pytest_itself_is_in_a_box():
    assert os.getppid() == 1, "the first process of the box started it"


def test_a_run_that_dies_when_a_turn_ends_leaves_nothing_and_ends_nothing_else(tmp_path, outside):
    code = f"""if True:
        import asyncio, os, signal
        from pathlib import Path
        from minicomb.protocols import SandboxSpec
        from tests.support.fakes import FakeSandbox

        async def main():
            sandbox = FakeSandbox(SandboxSpec(), Path({str(tmp_path)!r}))
            await sandbox.exec({LEAVE!r})
            sandbox._box.end = lambda: os.kill(os.getpid(), signal.SIGKILL)
            await sandbox.restart()

        asyncio.run(main())"""
    assert subprocess.run([sys.executable, "-c", code], cwd=ROOT, timeout=20).returncode == -9

    with (tmp_path / "lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # Waits until the program that held it has ended.
