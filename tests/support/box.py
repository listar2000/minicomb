"""A box for what the tests start: a process namespace of Linux.

When the first process in it ends, the kernel ends all the others before anybody hears of it. So nothing ever looks for
processes to end them, and nothing in a box can reach a process outside. On a Mac there are no boxes.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

IS_POSSIBLE = sys.platform == "linux"

_OUTSIDE = "MINICOMB_TESTS_OUTSIDE"
"""The variable that names the namespace in which pytest was called."""


def in_new_box(*command: str) -> list[str]:
    """The command that runs `command` in a new box, and ends when that has ended."""
    user = [] if os.geteuid() == 0 else ["--user", "--map-current-user"]
    return ["unshare", *user, "--pid", "--fork", "--kill-child", "--mount-proc", *command]


def move_pytest() -> None:
    """Start pytest again, in a box, if it is not in one yet. Without a box, refuse to run."""
    here = os.readlink("/proc/self/ns/pid")
    if os.environ.get(_OUTSIDE, here) != here:
        return
    tried = subprocess.run(in_new_box("true"), capture_output=True, text=True)
    if tried.returncode:
        raise pytest.UsageError(
            "the tests start and end programs, so they run only in a process namespace of their own, and this computer "
            f"does not allow one: {tried.stderr.strip()}\nOn Ubuntu, this allows it until the next start: "
            "sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0"
        )
    os.environ[_OUTSIDE] = here
    # The first process has to be a shell: it takes care of those whose parent has ended, and pytest hears SIGTERM.
    command = in_new_box("bash", "-c", '"$@"; exit $?', "bash", sys.executable, *sys.orig_argv[1:])
    os.execvp(command[0], command)


class Box:
    """A box that is there until `end`, or until this process ends, however that happens."""

    def __init__(self) -> None:
        self._first = subprocess.Popen(
            in_new_box("bash", "-c", "echo; read"),
            env={"PATH": os.environ["PATH"]},  # What runs in the box could read the others.
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        assert self._first.stdout
        if not self._first.stdout.readline():
            raise RuntimeError(f"there is no box for a fake sandbox: {self._first.communicate()[1].decode()}")

    def join(self, folder: Path, *command: str) -> list[str]:
        """The command that runs `command` in this box and in `folder`."""
        spaces = f"/proc/{self._first.pid}/ns"
        user = [] if os.geteuid() == 0 else [f"--user={spaces}/user", "--preserve-credentials"]
        enter = ["nsenter", *user, f"--pid={spaces}/pid_for_children", f"--mount={spaces}/mnt"]
        return [*enter, "env", "-C", str(folder), *command]

    def end(self) -> None:
        """End everything in it. Ending twice is fine."""
        if self._first.returncode is None:
            self._first.communicate(b"\n")
