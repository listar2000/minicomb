"""The commits of an item in LayerFS, on the machine that holds them. `layers.py` sends this file there with
`on_machine.py`, which uses it. It needs what `on_machine.py` needs, and LayerFS.

Everything is in one store. Each commit without a parent is a project there, and each commit is a branch in the project
of the first commit of its line, under its own ID, which nobody changes any more. The files are in the folder `w`,
because LayerFS takes some names at the top of a project for its own.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import time
from collections.abc import Iterable

PROGRAM = "/opt/layerfs/current/bin/layerfs"
USER = "layerfs"
"""LayerFS mounts nothing for root on the machine itself."""
MOST_MOUNTS = 256
NOTHING = ("none", "main")
"""The project and the branch of a commit without files."""


class Refused(Exception):
    """LayerFS did not do what it was asked."""

    def __init__(self, kind: str, text: str) -> None:
        super().__init__(f"LayerFS: {kind}: {text}")
        self.kind = kind


class Store:
    def __init__(self, folder: str, saved: str) -> None:
        self._folder, self._saved = folder, saved
        self._home, self.mounts = f"{folder}/home", f"{folder}/mounts"

    def prepare(self) -> None:
        """Start with what the last save has, or with nothing."""
        os.chmod("/dev/fuse", 0o666)
        os.makedirs(self.mounts)
        os.makedirs(f"{self._folder}/none/w")
        is_new = not os.path.exists(self._saved)
        if not is_new:
            shutil.copytree(self._saved, self._home)
        subprocess.run(["chown", "-R", f"{USER}:{USER}", self._folder], check=True)
        if is_new:
            self._call("store", "create", "s")
            self.start(NOTHING[0], f"{self._folder}/none")
        self._call("machine", "update", "linux-host", "--workspaces", str(MOST_MOUNTS))
        self.mount("try", *NOTHING)  # This starts the daemon, before anything holds a lock that it would inherit.

    def keep(self, projects: Iterable[str]) -> None:
        """Put a copy of these projects where the next save finds it. The store itself is one file that changes all the
        time, and a save may take some of its parts earlier than others."""
        new, store = f"{self._saved}.new", "store/s"
        shutil.rmtree(new, ignore_errors=True)
        records = ["layerfs.json", "generation", f"{store}/record.json"]
        for name in (*records, *(f"{store}/project/{project}/record.json" for project in (NOTHING[0], *projects))):
            os.makedirs(os.path.dirname(f"{new}/{name}"), 0o700, exist_ok=True)
            shutil.copy(f"{self._home}/{name}", f"{new}/{name}")
        live, copy = (sqlite3.connect(f"{place}/{store}/store.sqlite") for place in (self._home, new))
        with contextlib.closing(live), contextlib.closing(copy):
            live.backup(copy)
        for folder, _, names in os.walk(new):
            os.chmod(folder, 0o700)
            for name in names:
                os.chmod(f"{folder}/{name}", 0o600)
        shutil.rmtree(self._saved, ignore_errors=True)
        os.rename(new, self._saved)

    def start(self, project: str, folder: str) -> None:
        """Make a project of what is in a folder, and its first commit."""
        self._once("project", "init", f"s/{project}", folder)
        self._once("branch", "fork", f"s/{project}", project)

    def mount(self, name: str, project: str, branch: str) -> str:
        """Return a folder that shows a commit, and that may be changed. If there is one of this name, it stays."""
        place = f"{self.mounts}/{name}"
        if not os.path.ismount(place):
            os.makedirs(place, exist_ok=True)
            shutil.chown(place, USER, USER)
            self._once("branch", "fork", f"s/{project}", name, branch)
            self._call(
                *("workspace", "mount", f"s/{project}", name, "--host", "--allow-other"),
                *("--name", name, "--path", place),
            )
        return f"{place}/w"

    def is_alive(self, name: str) -> bool:
        """Whether a mounted folder still shows its files. When the daemon ends, none does any more."""
        try:
            os.statvfs(f"{self.mounts}/{name}")
        except OSError:
            return False
        return True

    def commit(self, name: str, project: str, id: str) -> None:
        """Keep what a mounted folder shows now as the commit `id`."""
        self._call("workspace", "commit", f"host:{name}")
        self._once("branch", "fork", f"s/{project}", id, name)

    def unmount(self, name: str) -> None:
        place = f"{self.mounts}/{name}"
        if os.path.ismount(place):
            self._call("workspace", "unmount", f"host:{name}")
        if os.path.isdir(place):
            os.rmdir(place)

    def export(self, project: str, branch: str, name: str, to: str) -> None:
        """Copy a file or folder of a commit to a place where nothing is yet."""
        shutil.chown(os.path.dirname(to), USER, USER)
        self._call("project", "export", f"s/{project}", to, "--branch", branch, "--path", f"/w/{name}".rstrip("/"))

    def _once(self, *command: str) -> None:
        """Make something that may be there from a try that was cut off."""
        try:
            self._call(*command)
        except Refused as error:
            if error.kind != "Exists":
                raise

    def _call(self, *command: str, tries: int = 5) -> None:
        env = {"PATH": os.environ["PATH"], "HOME": self._folder, "LAYERFS_ROOT": self._folder, "LAYERFS_CALLER": "me"}
        # It has the lock of whoever asks, too, in case it outlives that.
        done = subprocess.run(
            [PROGRAM, *command, "--json"],
            **{"user": USER, "group": USER, "extra_groups": []},
            **{"env": env, "cwd": "/", "stdin": subprocess.DEVNULL, "close_fds": False},
            **{"capture_output": True, "text": True, "check": False},
        )
        if done.returncode:
            said = (done.stdout.strip() or done.stderr.strip() or "nothing").splitlines()[-1]
            answer = json.loads(said) if said.startswith("{") else {"error": "Failed", "message": said}
            if answer["error"] == "Busy" and tries:  # It is that also when a signal came in between.
                time.sleep(0.2)
                self._call(*command, tries=tries - 1)
                return
            raise Refused(answer["error"], f"{' '.join(command[:4])}: {answer['message']}")
