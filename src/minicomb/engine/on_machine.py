"""The views of an item, on the machine that holds them. `layers.py` sends this file there, with the modules that it
imports, and calls it as root. It needs Python 3.9 and nothing that is not in the standard library.

Each call is one process. It reads what to do from its standard input, and prints an answer that says how to notice when
a part of it got lost. Any call may be killed at any moment and made again: whatever others can see appears by one
`rename`.

    /mc/commits/, /mc/files/    a store, with the commits that views here have shown, and the contents
    /mc/safe.json               the folders in `files/` that were complete when the last save began
    /mc/views/<id>/             one view
        workspace/files/        what it shows of its commit, each file one more name of the one in the store
        workspace/up/           what its turn changed
        system/up/              what it changed outside of the workspace
    /mc/run/, /mc/stage/        locks, and what is being made

So making a commit costs as much as it changes, and showing one as much as there is to see. OverlayFS never writes to
what is under a view, and nothing else here writes to a file that is in the store.

The commands of a turn run in a box, a container that `crun` makes. When the turn ends, the box ends with everything in
it. Nothing here looks for processes.
"""

from __future__ import annotations

import bisect
import contextlib
import fcntl
import hashlib
import itertools
import json
import os
import select
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import traceback
import uuid
from collections.abc import Collection, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from minicomb.engine import trees
from minicomb.engine.secrets import Secrets
from minicomb.engine.store import Store, as_json, from_json
from minicomb.engine.trees import File, Tree
from minicomb.folders import content_of

TOP = str(Path(__file__).resolve().parents[3])
"""`/mc`. This file is in `helper/minicomb/engine/` there."""
MC = Store(Path(TOP))
FILES, COMMITS, VIEWS, RUN, STAGE, TRASH = (
    f"{TOP}/{name}" for name in ("files", "commits", "views", "run", "stage", "trash")
)
SAFE = f"{TOP}/safe.json"
CRUN = ["/usr/local/lib/minicomb/crun", "--cgroup-manager=cgroupfs", f"--root={RUN}/crun"]
OPAQUE = "trusted.overlay.opaque"
"""On a folder that a view made, it hides what the commit has in this folder."""

HIDDEN = (TOP, "/run/netns", "/run/mount", "/state/exec")
"""What a view does not see of the machine: other views and commits, and, where Sail keeps it, what each command has
said. Nothing else on the machine changes after `prepare`. It must not, because the views stand on it, and OverlayFS
wants what is under it to stay as it is."""

RIGHTS = (
    "CHOWN DAC_OVERRIDE FSETID FOWNER SETGID SETUID SETPCAP "
    "NET_BIND_SERVICE NET_RAW SYS_CHROOT KILL AUDIT_WRITE SETFCAP"
)
"""What root may do in a view: what Docker allows, but no devices. Through that of the disk, a view could read what it
must not see."""
COMMAND = 'IFS= read -rd "" command; eval "$command"'
"""Runs the command that it reads up to a NUL. What follows is the command's own input."""
TIMED_OUT = 124
MOST_PROCESSES = 16_384
"""How many processes and threads a view may have, so that others can still start some. It is half of what Linux allows
a whole machine by default, and far more than any honest build has."""
MOST_OPEN_FILES = 1 << 20
"""How many files a process may have open, as in a container of Docker. Some machines allow 1,024, too few for a
server."""


class Problem(Exception):
    """Something that `layers.py` turns into an error of minicomb, by its `kind`."""

    def __init__(self, kind: str, text: str) -> None:
        super().__init__(text)
        self.kind = kind


# The machine


def prepare() -> dict[str, Any]:
    """Make the machine ready, before anything else is asked of it, and say which folders of contents it has. If it was
    made from a save, those are the ones that were complete when the save began."""
    _check_tools()
    safe = set(load(SAFE) or [])
    for folder in (COMMITS, VIEWS, RUN, STAGE, *(f"{FILES}/{id}" for id in _ids(FILES) if id not in safe)):
        _discard(folder)
    for folder in (FILES, COMMITS, VIEWS, RUN, STAGE, TRASH, f"{TOP}/work"):
        os.makedirs(folder, exist_ok=True)
    _sweep()
    try:
        _prepare_networks()
        _try_box()
    except (OSError, RuntimeError) as error:
        raise Problem("machine", str(error)) from error
    return {"folders": sorted(safe)}


def _check_tools() -> None:
    missing = [tool for tool in ("bash", "ip", "iptables", "mount", "unshare", CRUN[0]) if not shutil.which(tool)]
    if missing:
        raise Problem("image", f"has no {' and no '.join(map(os.path.basename, missing))}")


def _prepare_networks() -> None:
    with open("/proc/sys/net/ipv4/ip_forward", "w") as setting:
        setting.write("1")
    _run(["iptables", "-w", "-P", "FORWARD", "ACCEPT"])  # Docker sets it to DROP, if it has started here before.
    ours = "10.77.0.0/16"
    _rule("nat", "POSTROUTING", "-s", ours, "!", "-d", ours, "-j", "MASQUERADE")
    _rule("filter", "FORWARD", "-s", ours, "-d", ours, "-j", "DROP")


def _try_box() -> None:
    """Start the box of an empty view and end it, so that a machine where that fails is refused at once."""
    view = uuid.uuid4().hex
    _make_view(view, {"at": None, "folder": ".", "sees": None, "writes": None, "evidence": [], "memory_mb": 64}, {})
    _start(view, 1)
    close(view)


def _rule(table: str, chain: str, *rule: str) -> None:
    command = ["iptables", "-w", "-t", table]
    if subprocess.run([*command, "-C", chain, *rule], capture_output=True, check=False).returncode:
        _run([*command, "-A", chain, *rule])


def name_safe() -> dict[str, Any]:
    """Call this before each save. What it returns is what a machine made from the save will have."""
    folders = _ids(FILES)
    _run(["sync", "--file-system", TOP])
    store(SAFE, folders)
    _run(["sync", SAFE, TOP])
    return {"folders": folders}


# Commits and contents


def take(commits: Mapping[str, str], uploaded: str | None) -> dict[str, Any]:
    """Take commits that were made elsewhere, and the folders of contents in the folder `uploaded` of `stage/`."""
    stage = Path(STAGE, uploaded or "none")
    folders = _ids(str(stage))
    for commit in commits.values():
        for file in from_json(json.loads(commit)["changed"]).values():
            if file and file.place.partition("/")[0] in folders and content_of(stage / file.place).hash != file.hash:
                raise Problem("lost", "a part of an upload got lost on its way")
    for folder in folders:
        MC.keep(stage / folder, folder)
    for id, commit in commits.items():
        MC.add(id, commit)
    return {}


def pick(places: Sequence[str], folder: str) -> dict[str, Any]:
    """Put these files, by their places, into a folder in `stage/`, to be downloaded."""
    _discard(f"{STAGE}/{folder}")
    MC.lay_out(Path(STAGE, folder), {place: Path(FILES, place) for place in places})
    return {}


# Views


def open_view(view: str, spec: Mapping[str, Any], reading: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    """Open a view that `spec` describes: `at`, `sees`, `writes`, `evidence`, `folder` and `memory_mb`. `reading` has a
    commit and a folder of it for each name."""
    with _locked(view):
        if not os.path.exists(f"{VIEWS}/{view}"):
            _make_view(view, spec, reading)
    return {}


def _make_view(view: str, spec: Mapping[str, Any], reading: Mapping[str, Sequence[str]]) -> None:
    stage = _new_folder(view)
    for folder in ("workspace", "system", *(f"reading/{name}" for name in reading)):
        for part in ("up", "all"):
            os.makedirs(f"{stage}/{folder}/{part}")
    for name, (commit, folder) in reading.items():
        MC.lay_out(trees.inside(MC.tree(commit), folder), Path(f"{stage}/reading/{name}/files"))
    for hidden in filter(os.path.exists, HIDDEN):
        os.makedirs(os.path.dirname(f"{stage}/system/up{hidden}"), exist_ok=True)
        os.mknod(f"{stage}/system/up{hidden}", stat.S_IFCHR, 0)
    _new_network(view)
    store(f"{stage}/view.json", {**spec, "reading": [*reading], "is_laid_out": False, "over": 0, "answers": {}})
    os.rename(stage, f"{VIEWS}/{view}")


def move(view: str, to: str, box: int) -> dict[str, Any]:
    """Show another commit from the next command on."""
    with _locked(view):
        _end(view, box)
        _finish_commit(view)
        now = load(f"{VIEWS}/{view}/view.json")
        store(f"{VIEWS}/{view}/view.json", {**now, "at": to, "is_laid_out": False})
    return {}


def close(view: str) -> dict[str, Any]:
    with _locked(view):
        now = load(f"{VIEWS}/{view}/view.json")
        if now:
            _run([*CRUN, "delete", "--force", view])
            _end_network(view)
            _discard(f"{VIEWS}/{view}")
            _sweep()
    return {}


def commit(view: str, id: str, box: int, keys: Sequence[str]) -> dict[str, Any]:
    """End the turn, which ran in `box`, and make the commit `id` of what is kept of it."""
    with _locked(view):
        now = load(f"{VIEWS}/{view}/view.json")
        if id not in now["answers"]:
            _end(view, box)
            _finish_commit(view)
            now = load(f"{VIEWS}/{view}/view.json")
        if id not in now["answers"]:
            _decide(view, now, id, keys)
            _finish_commit(view)
            now = load(f"{VIEWS}/{view}/view.json")
        return now["answers"][id]


def _decide(view: str, now: Mapping[str, Any], id: str, keys: Sequence[str]) -> None:
    """Sort what the turn left, and write down what becomes of it. Until that is written, nothing is changed that a
    second try would not find as it was."""
    up = f"{VIEWS}/{view}/workspace/up"
    before = trees.inside(MC.tree(now["at"]), now["folder"])
    shown = _shown(before, now)
    for _path, entry in _walk(up):  # What OverlayFS has noted there, and who had the file, is of no use in a commit.
        if entry.is_file(follow_symlinks=False):
            _forget_attributes(entry.path)
            os.chown(entry.path, 0, 0)
    files = MC.take_in(Path(up), Secrets.of(keys), id)
    others, gone = _others(up, shown)
    left = {**{name: file for name, file in shown.items() if name not in gone}, **files}
    turn = trees.sort_turn(before, shown, _patterns(now["writes"]), left, others)
    changed = trees.difference(before, turn.files)
    new = {name: file for name, file in changed.items() if file}
    MC.lay_out(
        _new_folder(id) / "new", {name: Path(up, name) if file.link is None else file for name, file in new.items()}
    )
    answer = {
        "commit": id if changed else now["at"],
        "changed": as_json({**changed, **trees.placed(id, new)}),
        "put_back": _names(turn.put_back),
        "left_out": _names(turn.left_out),
    }
    store(f"{VIEWS}/{view}/decision.json", {"id": id, "answer": answer, "beside": [*turn.left_out]})


def _finish_commit(view: str) -> None:
    """Do what the last `_decide` wrote down, if that has not been done to its end."""
    path = f"{VIEWS}/{view}"
    decision = load(f"{path}/decision.json")
    if not decision:
        return
    id, answer = decision["id"], decision["answer"]
    now = load(f"{path}/view.json")
    if id not in now["answers"]:  # Else it was killed after that, and what is there now is of a later turn.
        if answer["commit"] == id and not MC.has(id):
            MC.keep(Path(STAGE, id, "new"), id)
            MC.make(id, now["at"], trees.under(now["folder"], from_json(answer["changed"])))
        _leave_only(f"{path}/workspace/up", decision["beside"])
        store(f"{path}/view.json", {**now, "at": answer["commit"], "is_laid_out": False, "answers": {id: answer}})
    os.unlink(f"{path}/decision.json")
    _discard(f"{STAGE}/{id}")
    _sweep()


def _others(up: str, shown: Tree) -> tuple[list[str], set[str]]:
    """What a turn made that is no file, folder or link, such as pipes, and which of the files that were `shown` are not
    there any more or have something else in their place."""
    others: list[str] = []
    names, gone = sorted(shown), set[str]()
    for name, entry in _walk(up):
        status = entry.stat(follow_symlinks=False)
        is_removed = stat.S_ISCHR(status.st_mode) and status.st_rdev == 0
        if stat.S_ISDIR(status.st_mode):
            if name not in shown and not _is_opaque(entry.path):
                continue
        elif not (is_removed or stat.S_ISREG(status.st_mode) or stat.S_ISLNK(status.st_mode)):
            others.append(name)
        gone.add(name)
        start = bisect.bisect_left(names, f"{name}/")
        gone.update(itertools.takewhile(lambda below, top=f"{name}/": below.startswith(top), names[start:]))
    return others, gone


def _shown(files: Tree, now: Mapping[str, Any]) -> dict[str, File]:
    return trees.shown_by(files, _patterns(now["sees"]), _patterns(now["writes"]), now["evidence"])


def _patterns(given: Sequence[str] | None) -> tuple[str, ...] | None:
    return None if given is None else tuple(given)


def _beside(up: str) -> dict[str, File]:
    """What a view has beside its commit, whatever it is."""
    there = _walk(up) if os.path.isdir(up) else ()
    return {name: File(name, 0, "") for name, entry in there if not entry.is_dir(follow_symlinks=False)}


def _leave_only(folder: str, names: Collection[str]) -> None:
    """Remove everything from what a view changed, but not these files and the folders on the way to them."""
    if not names:
        _discard(folder)
        os.makedirs(folder, exist_ok=True)
        return
    staying, folders = set(names), trees.folders_of(names)
    for name, entry in _walk(folder, folders):
        if entry.is_dir(follow_symlinks=False):
            if name not in folders:
                _discard(entry.path)
            elif _is_opaque(entry.path):
                os.removexattr(entry.path, OPAQUE)
        elif name not in staying:
            os.unlink(entry.path)
        else:  # If it was moved from a file of the commit, OverlayFS would go on taking the two for one file.
            _forget_attributes(entry.path)


# The box of a turn


def run(view: str, box: int, cwd: str, env: Mapping[str, str], timeout_s: float | None) -> dict[str, Any]:
    """Run the command that comes next on the standard input of this process. The boxes of a view are counted. The first
    command in one starts it, and it ends when `commit`, `move` or `stop` says so, or when a command takes too long. It
    never starts again, so a command that comes late does nothing."""
    with _locked(view):
        now = load(f"{VIEWS}/{view}/view.json")
        if not now or box <= now["over"]:
            raise Problem("over", "its box has ended")
        if box > now["over"] + 1 or not _is_running(view):
            _start(view, box)
    process = os.memfd_create("process")  # The variables may be secret. So they are on no disk and in no list.
    with open(process, "w", closefd=False) as file:
        json.dump(_process(["bash", "-c", COMMAND], cwd, {"HOME": "/root", **os.environ, **env}), file)
    joined = subprocess.Popen([*CRUN, "exec", f"--process=/proc/self/fd/{process}", view], pass_fds=[process])
    waiting = select.poll()
    waiting.register(os.pidfd_open(joined.pid), select.POLLIN)
    if waiting.poll(None if timeout_s is None else max(timeout_s, 0) * 1000):
        code = joined.wait()
        return {"exit_code": code if code >= 0 else 128 - code, "is_over": False}
    stop(view, box)
    joined.wait()
    return {"exit_code": TIMED_OUT, "is_over": True}


def stop(view: str, box: int) -> dict[str, Any]:
    """End a box with everything in it. If it has not started yet, it never will."""
    with _locked(view):
        _end(view, box)
    return {}


def _end(view: str, box: int) -> None:
    now = load(f"{VIEWS}/{view}/view.json")
    if now and box > now["over"]:
        _run([*CRUN, "delete", "--force", view])
        store(f"{VIEWS}/{view}/view.json", {**now, "over": box})


def _is_running(view: str) -> bool:
    said = subprocess.run([*CRUN, "state", view], capture_output=True, check=False)
    return not said.returncode and json.loads(said.stdout)["status"] == "running"


def _start(view: str, box: int) -> None:
    """Start a box that shows the view, with what its turn has changed so far."""
    path = f"{VIEWS}/{view}"
    _run([*CRUN, "delete", "--force", view])  # The one before, or what is left of this one if it ended by itself.
    now = load(f"{path}/view.json")
    if not now["is_laid_out"]:
        _lay_out(view, now)
    store(f"{path}/view.json", {**now, "over": box - 1, "is_laid_out": True})
    shown = ["workspace", *(f"reading/{name}" for name in now["reading"])]
    commands = [
        _overlay(f"{path}/system", "/"),
        *(_overlay(f"{path}/{name}", f"{path}/{name}/files") for name in shown),
    ]
    commands += [[*CRUN, "run", "--detach", f"--bundle={path}", view]]
    with open(f"{path}/config.json", "w") as file:
        json.dump(_config(view, now, {f"/{name}": f"{path}/{name}/all" for name in shown}), file)
    # The mounts are in a mount namespace that only the box has, so they end with it.
    _run(["unshare", "--mount", "bash", "-ec", "\n".join(map(shlex.join, commands))])


def _overlay(place: str, files: str) -> list[str]:
    """How to mount the folder `files` at `all` in the folder `place`. What is changed goes to `up` there."""
    shutil.rmtree(f"{place}/work", ignore_errors=True)
    os.mkdir(f"{place}/work")
    # No feature that would leave something else than files in `up`. Nothing has to be on the disk before a save, so a
    # program that waits for the disk need not.
    options = "redirect_dir=off,metacopy=off,index=off,volatile"
    options += f",lowerdir={files},upperdir={place}/up,workdir={place}/work"
    return ["mount", "-t", "overlay", "-o", options, "overlay", f"{place}/all"]


def _config(view: str, now: Mapping[str, Any], shown: Mapping[str, str]) -> dict[str, Any]:
    """What `crun` has to know about a box, in the words of the Open Container Initiative. Beside its files, a view has
    what a container of Docker has."""
    quiet = ["nosuid", "noexec", "nodev"]
    mounts = [
        ("/proc", "proc", quiet),
        ("/dev", "tmpfs", ["nosuid", "mode=755"]),
        ("/dev/pts", "devpts", ["nosuid", "noexec", "newinstance", "ptmxmode=0666", "mode=0620"]),
        ("/dev/shm", "tmpfs", ["nosuid", "nodev", "mode=1777"]),
        ("/sys", "sysfs", [*quiet, "ro"]),
        ("/sys/fs/cgroup", "cgroup", [*quiet, "ro"]),
    ]
    # It waits for whatever loses its parent, and Linux lets nothing in the box kill it.
    first = {
        **_process(["bash", "-c", "sleep infinity & wait"], "/", {"PATH": os.environ["PATH"]}),
        "oomScoreAdj": -999,
    }
    return {
        "ociVersion": "1.0.2",
        "root": {"path": f"{VIEWS}/{view}/system/all"},
        "process": first,
        "mounts": [
            *({"destination": at, "type": kind, "source": kind, "options": options} for at, kind, options in mounts),
            *({"destination": at, "type": "bind", "source": it, "options": ["rbind"]} for at, it in shown.items()),
        ],
        "linux": {
            "namespaces": [
                *({"type": kind} for kind in ("pid", "ipc", "uts", "mount", "cgroup")),
                {"type": "network", "path": f"/run/netns/{view}"},
            ],
            "cgroupsPath": f"/mc/{view}",
            # When the programs of a view want more, Linux kills the largest of them, and nothing else.
            "resources": {
                "memory": {"limit": now["memory_mb"] << 20},
                "pids": {"limit": MOST_PROCESSES},
                "devices": [{"allow": False, "access": "rwm"}],
            },
            "maskedPaths": ["/proc/kcore", "/proc/keys", "/proc/timer_list", "/sys/firmware"],
            "readonlyPaths": ["/proc/bus", "/proc/fs", "/proc/irq", "/proc/sys", "/proc/sysrq-trigger"],
        },
    }


def _process(command: Sequence[str], cwd: str, env: Mapping[str, str]) -> dict[str, Any]:
    rights = [f"CAP_{right}" for right in RIGHTS.split()]
    return {
        "args": command,
        "cwd": cwd,
        "env": [f"{name}={value}" for name, value in env.items()],
        "user": {"uid": 0, "gid": 0},
        "capabilities": {kind: rights for kind in ("bounding", "effective", "permitted")},
        "rlimits": [{"type": "RLIMIT_NOFILE", "soft": MOST_OPEN_FILES, "hard": MOST_OPEN_FILES}],
    }


def _lay_out(view: str, now: Mapping[str, Any]) -> None:
    """Put what a view shows of its commit under its workspace. What earlier turns left beside the commit gives way."""
    workspace = f"{VIEWS}/{view}/workspace"
    shown = _shown(trees.inside(MC.tree(now["at"]), now["folder"]), now)
    _leave_only(f"{workspace}/up", trees.beside_of(shown, _beside(f"{workspace}/up")))
    _discard(f"{workspace}/files")
    _sweep()
    MC.lay_out(shown, Path(f"{workspace}/files"))


def _new_network(view: str) -> None:
    """A network of its own for a view, with ports of its own and a way out through the machine's."""
    _end_network(view)  # Of an `open_view` that was broken off.
    _run(["ip", "netns", "add", view])
    number = next(number for number in itertools.count(1) if _is_new_link(f"mc{number}", view))
    outer, inner = (f"10.77.{number // 64}.{number % 64 * 4 + end}" for end in (1, 2))
    commands = f"""\
ip -batch - <<< 'addr add {outer}/30 dev mc{number}
    link set mc{number} up'
ip -n {view} -batch - <<< 'addr add {inner}/30 dev eth0
    link set lo up
    link set eth0 up
    route add default via {outer}'"""
    _run(["bash", "-ec", commands])


def _is_new_link(name: str, view: str) -> bool:
    """Make the link from the machine to the network of a view, unless there is one of this name."""
    if os.path.exists(f"/sys/class/net/{name}"):
        return False
    link = ["ip", "link", "add", name, "type", "veth", "peer", "name", "eth0", "netns", view]
    made = subprocess.run(link, capture_output=True, text=True, check=False)
    if made.returncode and "exists" not in made.stderr:
        raise RuntimeError(f"no network for a view: {made.stderr}")
    return not made.returncode


def _end_network(view: str) -> None:
    """End the network of a view, if there is one. With it goes its link to the machine's."""
    subprocess.run(["ip", "netns", "del", view], capture_output=True, check=False)


# Small things


def _walk(folder: str, only: Collection[str] | None = None) -> Iterator[tuple[str, os.DirEntry[str]]]:
    """Everything below a folder by name, without following a link. With `only`, it looks into no other folders."""
    waiting = [""]
    while waiting:
        top = waiting.pop()
        with os.scandir(f"{folder}/{top}") as entries:
            found = list(entries)
        for entry in found:
            name = top + entry.name
            is_folder = entry.is_dir(follow_symlinks=False)
            yield name, entry
            if is_folder and (only is None or name in only) and os.path.isdir(entry.path):
                waiting.append(f"{name}/")


def _names(names: Collection[str]) -> dict[str, Any]:
    told = trees.names_of(names)
    return {"count": told.count, "first": told.first}


def _forget_attributes(path: str) -> None:
    for attribute in os.listxattr(path, follow_symlinks=False):
        os.removexattr(path, attribute, follow_symlinks=False)


def _is_opaque(folder: str) -> bool:
    return OPAQUE in os.listxattr(folder) and os.getxattr(folder, OPAQUE) == b"y"


def _ids(folder: str) -> list[str]:
    return sorted(os.listdir(folder)) if os.path.isdir(folder) else []


def _new_folder(name: str) -> Path:
    """An empty folder in which something is made. A try that was cut off may have left one."""
    path = Path(STAGE, name)
    _discard(str(path))
    path.mkdir()
    return path


def _discard(path: str) -> None:
    """Take a folder out of the way at once. `_sweep` deletes it."""
    os.makedirs(TRASH, exist_ok=True)
    with contextlib.suppress(FileNotFoundError):
        os.rename(path, f"{TRASH}/{uuid.uuid4().hex}")


def _sweep() -> None:
    """Delete what was discarded, and do not wait for that."""
    old = [f"{TRASH}/{name}" for name in os.listdir(TRASH)]
    if old:
        nothing = subprocess.DEVNULL
        subprocess.Popen(
            ["rm", "-rf", *old[:1000]], stdin=nothing, stdout=nothing, stderr=nothing, start_new_session=True
        )


@contextlib.contextmanager
def _locked(name: str) -> Iterator[None]:
    """Only one call at a time does something with a view or a commit. If it is killed, the next one may."""
    os.makedirs(f"{RUN}/locks", exist_ok=True)
    with open(f"{RUN}/locks/{name}", "w") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        os.set_inheritable(file.fileno(), True)  # What `_run` starts has the lock too, in case it outlives this call.
        yield


def load(path: str) -> Any:
    try:
        with open(path, "rb") as file:
            return json.load(file)
    except FileNotFoundError:
        return None


def store(path: str, value: Any) -> None:
    with open(f"{path}.new", "w") as file:
        json.dump(value, file)
    os.replace(f"{path}.new", path)


def _run(command: Sequence[str]) -> None:
    """Run a command to its end."""
    # What it says goes to a file without a name, because what it leaves running may hold that open.
    with tempfile.TemporaryFile("w+", dir=RUN) as said:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=said, stderr=said, close_fds=False, check=False)
        if done.returncode:
            said.seek(0)
            raise RuntimeError(f"{' '.join(command[:4])}: {said.read()[-2000:]}")


OPERATIONS = {each.__name__: each for each in (prepare, name_safe, take, pick, open_view, move, close, stop, commit)}


def main() -> None:
    """The request is JSON, after a line with its length and hash."""
    os.umask(0o022)
    line = b""
    while not line.endswith(b"\n"):
        line += os.read(0, 1) or sys.exit("no request came")
    length, hash = line.decode().split()
    given = b""
    while len(given) < int(length):
        given += os.read(0, int(length) - len(given)) or sys.exit("a part of the request got lost")
    if hashlib.sha256(given).hexdigest() != hash:
        sys.exit("a part of the request got lost")
    request = json.loads(given)
    operation = request.pop("do")
    if operation == "run":
        mark = request.pop("mark")
        try:
            end = run(**request)
        except Exception as error:
            end = {"problem": f"{type(error).__name__}: {error}"}
        # Without this, whoever asked knows that this process was killed, and not the command.
        os.write(2, f"{mark}{json.dumps(end)}{mark}".encode())
        return
    try:
        answer = OPERATIONS[operation](**request)
    except Problem as problem:
        answer = {"problem": problem.kind, "text": str(problem)}
    except Exception:
        answer = {"problem": "bug", "text": traceback.format_exc()}
    text = json.dumps(answer)
    print(hashlib.sha256(text.encode()).hexdigest(), text, end="")
