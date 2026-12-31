"""The views of an item, on the machine that holds them. `layers.py` sends this file there, with the modules that it
imports, and calls it as root. It needs Python 3.9 and nothing that is not in the standard library.

Each call is one process, which reads what to do from its standard input and prints an answer. Any call may be killed at
any moment and made again: whatever others can see appears by one `rename`.

    /mc/commits/, /mc/data/, /mc/work/   a `Store`, with the commits that views have shown or made
    /mc/safe.json           the commits that were complete when the last save began
    /mc/views/<id>/         one view
        view.json           what it shows, and what `layers.py` wants to find again with it
        workspace/up/       what its reply changed
        system/up/          what it changed outside of the workspace
    /mc/run/, /mc/uploads/  locks, and what this computer gets
    /mc.shown/<id>/         the files under a view, which are not in a save

A file under a view has the size, mode and time that a commit gives it, but only points to its content (`_show`). So
making a commit costs as much as it changes, showing the next one too, and no view notices what others do.

The commands of a reply run in a box, a container that `crun` makes. When the reply ends, the box ends with everything
in it. Nothing here looks for processes.
"""

from __future__ import annotations

import base64
import contextlib
import errno
import fcntl
import itertools
import json
import os
import re
import select
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import traceback
import uuid
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from minicomb.engine import trees
from minicomb.engine.secrets import Secrets
from minicomb.engine.store import Store, from_json, name_of
from minicomb.engine.trees import File, Tree
from minicomb.folders import content_of
from minicomb.patterns import covers

HELPER = str(Path(__file__).resolve().parents[2])
"""`/mc.helper`, which has this program. It is not in `/mc`, where one that only reads a save may not write."""
TOP = HELPER.removesuffix(".helper")
"""`/mc`."""
MC = Store(Path(TOP))
DATA, COMMITS, WORK, VIEWS, RUN, UPLOADS, TRASH = (
    f"{TOP}/{name}" for name in ("data", "commits", "work", "views", "run", "uploads", "trash")
)
SHOWN = f"{TOP}.shown"
"""Modal would save each file in it with as many zeros as it has bytes."""
OUT = f"{HELPER}/out"
"""What is on its way to minicomb's computer."""
SAFE = f"{TOP}/safe.json"
CRUN = ["/usr/local/lib/minicomb/crun", "--cgroup-manager=cgroupfs", f"--root={RUN}/crun"]
GROUPS = "/sys/fs/cgroup"

OPAQUE = "trusted.overlay.opaque"
"""On a folder that a view made, it hides what the commit has in this folder."""

HIDDEN = (TOP, SHOWN, HELPER, "/run/netns", "/run/mount", "/state/exec")
"""What a view does not see of the machine: other views and commits, and, where Sail keeps it, what each command has
said. Nothing else on the machine changes after `prepare`. It must not, because the views stand on it, and OverlayFS
wants what is under it to stay as it is."""

RIGHTS = (
    "CHOWN DAC_OVERRIDE FSETID FOWNER SETGID SETUID SETPCAP "
    "NET_BIND_SERVICE NET_RAW SYS_CHROOT KILL AUDIT_WRITE SETFCAP"
)
"""What root may do in a view: what Docker allows, but no devices. Through that of the disk, a view could read what it
must not see."""
ALL_RIGHTS = (
    f"{RIGHTS} AUDIT_CONTROL AUDIT_READ BLOCK_SUSPEND BPF CHECKPOINT_RESTORE DAC_READ_SEARCH IPC_LOCK IPC_OWNER LEASE "
    "LINUX_IMMUTABLE MAC_ADMIN MAC_OVERRIDE MKNOD NET_ADMIN NET_BROADCAST PERFMON SYSLOG SYS_ADMIN SYS_BOOT SYS_MODULE "
    "SYS_NICE SYS_PACCT SYS_PTRACE SYS_RAWIO SYS_RESOURCE SYS_TIME SYS_TTY_CONFIG WAKE_ALARM"
)
"""In a view that is `privileged`, as with that of Docker."""
MASKED = ["/proc/kcore", "/proc/keys", "/proc/timer_list", "/sys/firmware"]
READ_ONLY = ["/proc/bus", "/proc/fs", "/proc/irq", "/proc/sys", "/proc/sysrq-trigger"]
VSOCK = {"index": 0, "value": 0xFFFFFFFF, "valueTwo": 40, "op": "SCMP_CMP_MASKED_EQ"}
"""`AF_VSOCK` as the first argument, of which Linux only reads the lower half."""
REFUSED = {
    "defaultAction": "SCMP_ACT_ALLOW",
    "architectures": [f"SCMP_ARCH_{name}" for name in ("X86_64", "X86", "X32", "AARCH64", "ARM")],
    "syscalls": [
        {"names": ["keyctl", "add_key", "request_key", "syslog"], "action": "SCMP_ACT_ERRNO"},
        {"names": ["socket"], "action": "SCMP_ACT_ERRNO", "args": [VSOCK]},
        # In a program of 32 bits, the rule above would refuse every socket. What Linux logs, it does.
        {"names": ["socketcall"], "action": "SCMP_ACT_LOG"},
    ],
}
"""What Linux does not keep apart for a box: its keys, its log, and with `AF_VSOCK`, the ports of the machine."""
NEW_USER = {"index": 0, "value": 1 << 28, "valueTwo": 1 << 28, "op": "SCMP_CMP_MASKED_EQ"}
"""`CLONE_NEWUSER` among the first argument."""
SHARED = {
    **REFUSED,
    "syscalls": [
        *REFUSED["syscalls"],
        {
            "names": [
                *("unshare", "setns", "mount", "umount", "umount2", "pivot_root", "open_tree", "move_mount", "fsopen"),
                *("fsconfig", "fsmount", "fspick", "mount_setattr", "open_by_handle_at", "init_module", "finit_module"),
                *("delete_module", "kexec_load", "kexec_file_load", "bpf", "perf_event_open", "userfaultfd"),
                *("io_uring_setup", "io_uring_enter", "io_uring_register"),
            ],
            "action": "SCMP_ACT_ERRNO",
        },
        {"names": ["clone"], "action": "SCMP_ACT_ERRNO", "args": [NEW_USER]},
        # Nobody can look into its arguments. After this answer, programs take `clone`.
        {"names": ["clone3"], "action": "SCMP_ACT_ERRNO", "errnoRet": errno.ENOSYS},
    ],
}
"""And on a machine that is a container, which has its Linux from somebody's computer: the calls through which most ways
out of a container led, and which Docker refuses too. Docker's own list is longer, because it says what is allowed."""
WHOLE = 0xEFFFFFFC
"""The number that Linux gives to the first namespace of processes, which only a whole machine has."""
COMMAND = 'IFS= read -rd "" command; eval "$command"'
"""Runs the command that it reads up to a NUL. What follows is the command's own input."""
TIMED_OUT = 124
MOST_PROCESSES = 16_384
"""How many processes and threads a view may have, so that others can still start some. It is half of what Linux allows
a whole machine by default, and far more than any honest build has."""
KEPT_PROCESSES = 1024
MOST_OPEN_FILES = 1 << 20
"""How many files a process may have open, as in a container of Docker. Some machines allow 1,024, too few for a
server."""


class Problem(Exception):
    """Something that `layers.py` turns into an error of minicomb, by its `kind`."""

    def __init__(self, kind: str, text: str) -> None:
        super().__init__(text)
        self.kind = kind


# The machine


def prepare(views: bool, is_saved: bool) -> dict[str, Any]:
    """Make the machine ready, before anything else is asked of it, and say which commits it has. If it was made from a
    save, those are the ones that were complete when the save began. Of its views, those stay that have a `memo` and
    need no other commit. A save that lacks something stays as it is, and so does all of it if `views` is false. Then
    it may be that of a machine that still runs, and nobody will open a view."""
    safe = _load(SAFE)
    if is_saved and not isinstance(safe, list):
        raise Problem("damaged", "the save does not say what it has")
    safe = safe or []
    known = {f"{COMMITS}/{id}.json" for id in safe}
    if gone := known - {*_paths(COMMITS)}:
        raise Problem("damaged", f"the save lacks {len(gone)} of its commits")
    used = {str(MC.place(hash)) for id in safe for hash in MC.contents(id)}
    if gone := used - {*_paths(DATA)}:
        raise Problem("damaged", f"the save lacks {len(gone)} of its contents")
    if not views:
        return {"commits": safe}
    stay = {path: view for path in _paths(VIEWS) if (view := _saved_view(path, safe))}
    others = {*_paths(DATA), *_paths(COMMITS), *_paths(VIEWS)} - used - known - stay.keys()
    for path in (RUN, WORK, UPLOADS, *others):  # They may not be whole.
        _discard(path)
    for folder in (DATA, COMMITS, WORK, VIEWS, RUN, TRASH, SHOWN):
        os.makedirs(folder, exist_ok=True)
    names = {os.path.basename(path) for path in stay}  # They get theirs anew below.
    _sweep(*(path for path in _paths(SHOWN) if os.path.basename(path) not in names))
    _check_tools()
    try:
        if os.path.exists(f"{GROUPS}/cgroup.type"):  # The group of a whole machine has no such file.
            _allow_groups(GROUPS)
            most = Path(f"{GROUPS}/pids.max").read_text().strip()
            if most != "max":  # The views together leave some for this program, which has to be able to end them.
                os.makedirs(f"{GROUPS}/mc", exist_ok=True)
                Path(f"{GROUPS}/mc/pids.max").write_text(str(int(most) - KEPT_PROCESSES))
        _prepare_networks()
        _try_box()
        for path, view in stay.items():  # Its networks, and the files under it, were not in the save.
            name = os.path.basename(path)
            _show_reading(name, view["reading"])
            _new_network(name)
            _store(f"{path}/view.json", {**view, "left": view["at"], "shows": None})
    except (OSError, RuntimeError) as error:
        raise Problem("machine", str(error)) from error
    return {"commits": safe}


def _saved_view(path: str, safe: Collection[str]) -> dict[str, Any] | None:
    """What a save says of a view that can stay."""
    try:
        view = _load(f"{path}/view.json")
    except ValueError:  # Sail can save the end of a new file as zeros.
        return None
    if not view or view.get("memo") is None:
        return None
    needed = {view["at"], *(commit for commit, _ in view["reading"].values())}
    return view if needed.issubset(safe) else None


def _check_tools() -> None:
    missing = [tool for tool in ("bash", "ip", "iptables", "mount", "unshare", CRUN[0]) if not shutil.which(tool)]
    if missing:
        raise Problem("image", f"has no {' and no '.join(map(os.path.basename, missing))}")


def _prepare_networks() -> None:
    with open("/proc/sys/net/ipv4/ip_forward") as setting:
        forwards = setting.read() == "1\n"
    if not forwards:  # In a container, nobody may write this, but Docker does.
        Path("/proc/sys/net/ipv4/ip_forward").write_text("1")
    _run(["iptables", "-w", "-P", "FORWARD", "ACCEPT"])  # Docker sets it to DROP, if it has started here before.
    _rule("nat", "POSTROUTING", "-s", "10.77.0.0/16", "!", "-o", "mc+", "-j", "MASQUERADE")
    _rule("filter", "FORWARD", "-i", "mc+", "-o", "mc+", "-j", "DROP")


def _try_box() -> None:
    """Start the box of an empty view and end it, so that a machine where that fails is refused at once."""
    view = uuid.uuid4().hex
    shown = {"at": None, "folder": ".", "sees": None, "writes": None, "evidence": [], "reading": {}, "name": None}
    _make_view(view, {**shown, "memory_mb": 64, "privileged": False})
    _start(view, 1)
    close(view)


def _rule(table: str, chain: str, *rule: str) -> None:
    command = ["iptables", "-w", "-t", table]
    if subprocess.run([*command, "-C", chain, *rule], capture_output=True, check=False).returncode:
        _run([*command, "-A", chain, *rule])


def name_safe(commits: Sequence[str]) -> dict[str, Any]:
    """Call this before each save, with commits that are all here, each with those that it came from. What it returns is
    what a machine made from the save will have."""
    with _locked("safe"):  # Whoever asks late takes none away.
        commits = [*{*commits, *(_load(SAFE) or [])}]
        _run(["sync", "--file-system", TOP])
        _store(SAFE, commits)
        _run(["sync", TOP])
    return {"commits": commits}


# Commits and contents


def take(commits: Mapping[str, str], blobs: Sequence[str], uploads: Sequence[str]) -> dict[str, Any]:
    """Take commits that were made elsewhere, as `Store.add` does. Those of their contents that are not here yet are in
    `blobs`, or in the last of these folders of `/mc/uploads`. The others are of tries that broke off."""
    with MC.work() as work:
        for number, content in enumerate(blobs):
            (work / str(number)).write_bytes(base64.b64decode(content))
        for path in itertools.chain(_paths(str(work)), *(_paths(f"{UPLOADS}/{name}") for name in uploads[-1:])):
            MC.keep(Path(path), content_of(Path(path)).hash)
    files = (file for commit in commits.values() for file in from_json(json.loads(commit)["changed"]).values())
    if not all(MC.place(file.hash).exists() for file in files if file and file.link is None):
        raise Problem("lost", "a part of an upload got lost on its way")
    for id, commit in commits.items():
        MC.add(id, commit)
    for name in uploads:
        _discard(f"{UPLOADS}/{name}")
    _sweep()
    return {}


def lacks(hashes: Sequence[str]) -> dict[str, Any]:
    return {"hashes": [hash for hash in hashes if not MC.place(hash).exists()]}


def contents(hashes: Sequence[str]) -> dict[str, Any]:
    return {"contents": [base64.b64encode(MC.place(hash).read_bytes()).decode() for hash in hashes]}


def lay_out(hashes: Sequence[str], folder: str) -> dict[str, Any]:
    """The contents as files in a new folder of `OUT`, to be downloaded. Whoever asks removes it with `discard`."""
    os.makedirs(f"{OUT}/{folder}")
    for hash in hashes:
        try:
            os.link(MC.place(hash), f"{OUT}/{folder}/{hash}")
        except OSError:  # With Docker, it is another file system.
            shutil.copyfile(MC.place(hash), f"{OUT}/{folder}/{hash}")
    return {}


def discard(folder: str) -> dict[str, Any]:
    shutil.rmtree(f"{OUT}/{folder}", ignore_errors=True)
    return {}


def describe(commits: Sequence[str]) -> dict[str, Any]:
    """These commits as `take` gets them."""
    return {"commits": {id: MC.commit(id) for id in commits}}


# Views


def open_view(view: str, spec: Mapping[str, Any]) -> dict[str, Any]:
    """Open a view that `spec` describes: `at`, `sees`, `writes`, `evidence`, `folder`, `memory_mb`, `privileged`,
    `name`, and `reading`, which has a commit and a folder of it for each name. If one with this `name` came with the
    save, that is the one, as it is there, and `id` says which."""
    if spec["name"]:
        named = (path for path in _paths(VIEWS) if (_load(f"{path}/view.json") or {}).get("name") == spec["name"])
        view = os.path.basename(next(named, view))
    with _locked(view):
        if not os.path.exists(f"{VIEWS}/{view}"):
            _make_view(view, spec)
        now = _load(f"{VIEWS}/{view}/view.json")
    return {"id": view, "at": now["at"], "over": now["over"], "memo": now["memo"]}


def _make_view(view: str, spec: Mapping[str, Any]) -> None:
    new = _new_folder(view)
    for folder in ("workspace", "system", *map(str, range(len(spec["reading"])))):
        for part in ("up", "all"):
            os.makedirs(f"{new}/{folder}/{part}")
    _show_reading(view, spec["reading"])
    for hidden in filter(os.path.exists, HIDDEN):
        os.makedirs(os.path.dirname(f"{new}/system/up{hidden}"), exist_ok=True)
        os.mknod(f"{new}/system/up{hidden}", stat.S_IFCHR, 0)
    os.mkdir(f"{new}/docker")
    _new_network(view)
    ended = {"left": None, "put_back": [], "beside": [], "answers": {}}  # As `_sort` says it of each reply.
    _store(f"{new}/view.json", {**spec, **ended, "is_laid_out": False, "shows": None, "over": 0, "memo": None})
    os.rename(new, f"{VIEWS}/{view}")


def _show_reading(view: str, reading: Mapping[str, tuple[str, str]]) -> None:
    shutil.rmtree(f"{SHOWN}/{view}", ignore_errors=True)  # Of a try that was cut off.
    for number, (commit, folder) in enumerate(reading.values()):
        _show(f"{SHOWN}/{view}/{number}", {}, trees.inside(MC.tree(commit), folder))


def move(view: str, to: str, box: int, memo: Any, known: Sequence[str] | None) -> dict[str, Any]:
    """Show another commit from the next command on. `known` is as `commit` takes it."""
    with _locked(view):
        _end_reply(view, box)
        now = _load(f"{VIEWS}/{view}/view.json")
        _note(view, {**_moved(now, to), "memo": memo}, known)
    return {}


def _note(view: str, now: Mapping[str, Any], known: Sequence[str] | None) -> None:
    """Write down how a view is now. If the next machine gets this disk, and not a copy of it from the last save, what
    it needs to go on with the view is named safe before. Then there are `known` commits."""
    if now["name"] and known is not None:
        needed, id = {*known}, now["at"]
        while id and id not in needed:
            needed.add(id)
            id = MC.read(id)[0]
        if not needed.issubset(_load(SAFE) or []):
            name_safe([*needed])
    _store(f"{VIEWS}/{view}/view.json", now)


def _moved(now: Mapping[str, Any], to: str) -> dict[str, Any]:
    """What is in `view.json` when the view shows another commit next. What was beside the last one gives way (W8)."""
    beside = now["beside"]
    if beside:  # Else nobody has to look through a large commit.
        beside = trees.fitting_beside(_shown(trees.inside(MC.tree(to), now["folder"]), now), beside)
    return {**now, "at": to, "beside": beside, "is_laid_out": False}


def close(view: str) -> dict[str, Any]:
    with _locked(view):
        now = _load(f"{VIEWS}/{view}/view.json")
        if now:
            _run([*CRUN, "delete", "--force", view])
            _end_network(view)
            _discard(f"{VIEWS}/{view}")
            _sweep(f"{SHOWN}/{view}")
    return {}


def commit(view: str, id: str, box: int, keys: Sequence[str], memo: Any, known: Sequence[str] | None) -> dict[str, Any]:
    """End the reply, which ran in `box`, and make the commit `id` of what is kept of it. `made` is that commit, as
    `Store.add` takes it, if something was kept. Without a `memo`, the one before stays. `known` are the commits that
    minicomb's computer knows to be here, because the memo may be about any of them. It is None if saves are copies: one
    may be under way, and has to find the list of commits as it was when it began."""
    with _locked(view):
        now = _load(f"{VIEWS}/{view}/view.json")
        if id not in now["answers"]:
            _end_reply(view, box)
            now = _load(f"{VIEWS}/{view}/view.json")
            now = _sort(view, now, id, Secrets.of(keys))
            if memo is not None:
                now["memo"] = memo
            _note(view, now, known)  # Until here, a second try finds everything as it was.
            _leave_only(f"{VIEWS}/{view}/workspace/up", now["beside"])  # Else a save would have the rest too.
            _sweep()
        done = now["answers"][id]
    return {"done": done, "made": MC.commit(id) if done["commit"] == id else None}


def _sort(view: str, now: Mapping[str, Any], id: str, secrets: Secrets) -> dict[str, Any]:
    """Make a commit of what the reply left, and return what is in `view.json` then: also the commit that it `left`,
    what was `put_back`, so that it looks new to a build, and what stays `beside` the commit."""
    if not now["is_laid_out"]:  # No command ran, so nothing changed.
        done = trees.committed(now["at"], {"left_out": now["beside"]})
        return {**now, "answers": {id: secrets.clean(asdict(done))}}
    up, writes = f"{VIEWS}/{view}/workspace/up", _patterns(now["writes"])
    before = trees.inside(MC.tree(now["at"]), now["folder"])
    shown = _shown(before, now)
    made, others, gone = _changes(up, shown)
    # What stays beside the commit may change again, and a kept content must not.
    fitting = trees.sort_reply(before, shown, writes, {name: File(name, 0, "") for name in made}, (), secrets).files
    kept = {name for name in made if name in fitting and covers(writes, name)}
    left = {name: file for name, file in shown.items() if name not in gone}
    for name in made - kept:  # Of what only this view has, nobody needs to know the content.
        left[name] = File(name, *(content_of(Path(up, name)) if name in shown else (0, "")))
    # In a privileged view, a device that the reply left, such as one of `losetup`, may still write to its files.
    left.update(MC.take_in(Path(up), secrets, sorted(kept), is_in_use=now["privileged"]))
    reply = trees.sort_reply(before, shown, writes, left, others, secrets)
    changed = trees.difference(before, reply.files)
    if changed:
        MC.make(id, now["at"], trees.under(now["folder"], changed))
    at = id if changed else now["at"]
    kinds = trees.kinds_of({*changed}, before, reply.files) | {"put_back": reply.put_back, "left_out": reply.left_out}
    as_before = made & (before.keys() - changed.keys())  # But something may have been built from it meanwhile.
    rest = {"left": at, "put_back": [*reply.put_back, *as_before], "beside": [*reply.left_out]}
    return _moved({**now, **rest, "answers": {id: secrets.clean(asdict(trees.committed(at, kinds)))}}, at)


def _changes(folder: str, shown: Collection[str]) -> tuple[set[str], list[str], set[str]]:
    """What a reply did, from what it changed: the files and links that it wrote, what else it made that no commit can
    have, such as pipes, and which files are not there any more of those that were `shown`."""
    files, covering = set[str](), set[str]()
    others: list[str] = []
    for name, entry in _walk(folder) if os.path.isdir(folder) else ():
        status = entry.stat(follow_symlinks=False)
        if stat.S_ISDIR(status.st_mode):
            if name in shown or _is_opaque(entry.path):
                covering.add(name)
            if _is_too_deep(entry):
                others.append(name)
            continue
        covering.add(name)
        if stat.S_ISREG(status.st_mode) or stat.S_ISLNK(status.st_mode):
            files.add(name)
        elif not (stat.S_ISCHR(status.st_mode) and status.st_rdev == 0):
            others.append(name)
    gone = covering.intersection(shown)
    if folders := covering & trees.folders_of(shown):
        gone.update(name for name in shown if any(way in folders for way in trees.around(name)))
    return files, others, gone


def _leave_only(folder: str, names: Sequence[str]) -> None:
    """Remove everything from what a view changed, but not these files and the folders on the way to them."""
    if not names:
        _discard(folder)
    os.makedirs(folder, exist_ok=True)
    staying = set(names)
    folders = staying | trees.folders_of(names)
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


def _shown(files: Tree, now: Mapping[str, Any]) -> dict[str, File]:
    return trees.shown_by(files, _patterns(now["sees"]), _patterns(now["writes"]), now["evidence"])


def _patterns(given: Sequence[str] | None) -> tuple[str, ...] | None:
    return None if given is None else tuple(given)


# The box of a reply


def run(view: str, box: int, cwd: str, env: Mapping[str, str], timeout_s: float | None) -> dict[str, Any]:
    """Run the command that comes next on the standard input of this process. The boxes of a view are counted. The first
    command in one starts it, and it ends when `commit`, `move` or `stop` says so, or when a command takes too long. It
    never starts again, so a command that comes late does nothing."""
    with _locked(view):
        now = _load(f"{VIEWS}/{view}/view.json")
        if not now or box <= now["over"]:
            raise Problem("over", "its box has ended")
        if box > now["over"] + 1 or not _is_running(view):
            _start(view, box)
    process = os.memfd_create("process")  # The variables may be secret. So they are on no disk and in no list.
    with open(process, "w", closefd=False) as file:
        variables = {"HOME": "/root", **os.environ, **env}
        json.dump(_process(["bash", "-c", COMMAND], cwd, variables, now["privileged"]), file)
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
    now = _load(f"{VIEWS}/{view}/view.json")
    if now and box > now["over"]:
        _run([*CRUN, "delete", "--force", view])
        _store(f"{VIEWS}/{view}/view.json", {**now, "over": box})


def _end_reply(view: str, box: int) -> None:
    """As `_end`, but not for a question that was asked again and comes after a later reply."""
    _end(view, box)
    if box < _load(f"{VIEWS}/{view}/view.json")["over"]:
        raise Problem("over", "its reply has ended")


def _is_running(view: str) -> bool:
    said = subprocess.run([*CRUN, "state", view], capture_output=True, check=False)
    return not said.returncode and json.loads(said.stdout)["status"] == "running"


def _start(view: str, box: int) -> None:
    """Start a box that shows the view, with what its reply has changed so far."""
    path = f"{VIEWS}/{view}"
    _run([*CRUN, "delete", "--force", view])  # The one before, or what is left of this one if it ended by itself.
    _lay_out(view)
    now = _load(f"{path}/view.json")
    _store(f"{path}/view.json", {**now, "over": box - 1})
    shown = {"/workspace": "workspace", **{f"/reading/{name}": str(n) for n, name in enumerate(now["reading"])}}
    commands = [
        _overlay(f"{path}/system", "lowerdir=/"),
        *(
            _overlay(f"{path}/{folder}", f"lowerdir+={SHOWN}/{view}/{folder},datadir+={DATA}")
            for folder in shown.values()
        ),
    ]
    commands += [[*CRUN, "run", "--detach", f"--bundle={path}", view]]
    folders = {place: f"{path}/{folder}/all" for place, folder in shown.items()}
    if now["privileged"]:
        folders["/var/lib/docker"] = f"{path}/docker"  # Docker's own layers cannot be on top of an overlay.
        for name in "docker", "docker.pid":  # With what is left there, Docker thinks that it still runs.
            _discard(f"{path}/system/up/run/{name}")
    with open(f"{path}/config.json", "w") as file:
        json.dump(_config(view, now, folders), file)
    # The mounts are in a mount namespace that only the box has, so they end with it.
    try:
        _run(["unshare", "--mount", "bash", "-ec", "\n".join(map(shlex.join, commands))])
    except RuntimeError as error:
        _diagnose(view, box, commands, error)
        raise
    if now["privileged"]:
        _allow_groups(f"{GROUPS}/mc/{view}")


def _diagnose(view: str, box: int, commands: Any, error: Any) -> None:  # TEMPORARY
    os.makedirs("/tmp/cut", exist_ok=True)
    if len(os.listdir("/tmp/cut")) > 6:
        return
    group = f"{GROUPS}/mc/{view}"
    first = subprocess.run(
        ["bash", "-c", f"""date +%T.%N; cd {group} && for f in cgroup.procs cgroup.events cgroup.freeze cgroup.type cgroup.stat memory.max memory.current memory.events memory.swap.max pids.max pids.current pids.events cgroup.controllers cgroup.subtree_control; do echo "$f: $(tr '\\n' ' ' < $f)"; done; ls -d */; echo mc: $(ls {GROUPS}/mc | wc -l) $(cat {GROUPS}/mc/pids.max {GROUPS}/mc/pids.current {GROUPS}/mc/cgroup.subtree_control | tr '\\n' ' ')"""],
        capture_output=True, text=True, check=False).stdout
    for mount in commands[:-1]:
        work = os.path.dirname(mount[-1]) + "/work"
        shutil.rmtree(work, ignore_errors=True)
        os.mkdir(work)
    subprocess.run([*CRUN, "delete", "--force", view], capture_output=True, check=False)
    again = [*commands]
    again[-1] = ["strace", "-f", "-s", "300", "-o", f"/tmp/strace-{view}", *commands[-1]]
    made = subprocess.run(["unshare", "--mount", "bash", "-ec", "\n".join(map(shlex.join, again))], capture_output=True, text=True, check=False)
    more = subprocess.run(
        ["bash", "-c", f"""grep -n 'killed\\|SIG\\| = -1' /tmp/strace-{view} | tail -n 30; echo; tail -n 50 /tmp/strace-{view}; ls -laR {RUN}/crun | head -30; echo; dmesg | tail -n 12; free -m; cat /proc/key-users; df -h {TOP} | tail -1; ls -la {VIEWS}/{view} {VIEWS}/{view}/system/up; ls -d /proc/[0-9]* | wc -l; cat {VIEWS}/{view}/view.json | cut -c1-1500; nproc; ulimit -a | grep -i 'proc\\|files\\|lock'"""],
        capture_output=True, text=True, check=False).stdout
    with open(f"/tmp/cut/diag-{uuid.uuid4().hex}", "w") as file:
        file.write(f"DIAG view={view} box={box} {error}\n{first}\nagain: {made.returncode} {made.stderr}\n{more}\nDIAGEND\n")


def _allow_groups(group: str) -> None:
    """Let a box, or a machine that is a container, make control groups in its own, as Docker does. For that, no process
    may be directly in that one."""
    commands = """\
cd "$1"; mkdir -p first
while read -r process < cgroup.procs; do echo "$process" > first/cgroup.procs || true; done
sed 's/^/+/; s/ / +/g' cgroup.controllers > cgroup.subtree_control"""
    _run(["bash", "-ec", commands, "bash", group])


def _overlay(place: str, files: str) -> list[str]:
    """How to mount `files` at `all` in the folder `place`. What is changed goes to `up` there."""
    shutil.rmtree(f"{place}/work", ignore_errors=True)
    os.mkdir(f"{place}/work")
    # No feature that would leave something else than files in `up`. Nothing has to be on the disk before a save, so a
    # program that waits for the disk need not.
    options = "redirect_dir=off,metacopy=off,index=off,volatile"
    options += f",{files},upperdir={place}/up,workdir={place}/work"
    return ["mount", "-t", "overlay", "-o", options, "overlay", f"{place}/all"]


def _config(view: str, now: Mapping[str, Any], shown: Mapping[str, str]) -> dict[str, Any]:
    """What `crun` has to know about a box, in the words of the Open Container Initiative. Beside its files, a view has
    what a container of Docker has, also with `--privileged`."""
    quiet, is_free = ["nosuid", "noexec", "nodev"], now["privileged"]
    of_system = quiet if is_free else [*quiet, "ro"]
    mounts = [
        ("/proc", "proc", quiet),
        ("/dev", "tmpfs", ["nosuid", "mode=755"]),
        ("/dev/pts", "devpts", ["nosuid", "noexec", "newinstance", "ptmxmode=0666", "mode=0620"]),
        ("/dev/shm", "tmpfs", ["nosuid", "nodev", "mode=1777", f"size={now['memory_mb'] // 2}m"]),
        ("/sys", "sysfs", of_system),
        ("/sys/fs/cgroup", "cgroup", of_system),
    ]
    # It waits for whatever loses its parent. Linux lets nothing in the box kill it, but its child.
    first = {
        **_process(["bash", "-c", "while :; do sleep infinity & wait; done"], "/", {"PATH": os.environ["PATH"]}, False),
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
            # When the programs of a view want more, Linux kills the largest of them, and nothing else. `swap` includes
            # the memory, so a view gets none, also on a machine that has some.
            "resources": {
                "memory": {"limit": now["memory_mb"] << 20, "swap": now["memory_mb"] << 20},
                "pids": {"limit": MOST_PROCESSES},
                "devices": [{"allow": is_free, "access": "rwm"}],
            },
            "seccomp": None if is_free else REFUSED if os.stat("/proc/self/ns/pid").st_ino == WHOLE else SHARED,
            "maskedPaths": [] if is_free else MASKED,
            "readonlyPaths": [] if is_free else READ_ONLY,
        },
    }


def _process(command: Sequence[str], cwd: str, env: Mapping[str, str], privileged: bool) -> dict[str, Any]:
    rights = [f"CAP_{right}" for right in (ALL_RIGHTS if privileged else RIGHTS).split()]
    return {
        "args": command,
        "cwd": cwd,
        "env": [f"{name}={value}" for name, value in env.items()],
        "user": {"uid": 0, "gid": 0},
        "capabilities": {kind: rights for kind in ("bounding", "effective", "permitted")},
        "rlimits": [{"type": "RLIMIT_NOFILE", "soft": MOST_OPEN_FILES, "hard": MOST_OPEN_FILES}],
    }


def _lay_out(view: str) -> None:
    """Let a view show its commit in its workspace, if it does not yet. What earlier replies left beside the commit
    gives way."""
    path, folder = f"{VIEWS}/{view}", f"{SHOWN}/{view}/workspace"
    now = _load(f"{path}/view.json")
    if now["is_laid_out"]:
        return
    old, new, left = (_shown(trees.inside(MC.tree(now[at]), now["folder"]), now) for at in ("shows", "at", "left"))
    if now["left"]:  # A build in the view has to notice each content that the last reply did not leave so.
        # If a try to do this was cut off, nobody knows which time a file had.
        as_left = {name: (file.hash, file.time) for name, file in left.items() if now["shows"]}
        same = {name for name, file in new.items() if as_left.get(name) == (file.hash, file.time)}
        others = new.keys() - same | new.keys() & {*now["put_back"]}
        new |= {name: replace(new[name], time=time.time_ns()) for name in others}
    _leave_only(f"{path}/workspace/up", now["beside"])
    _store(f"{path}/view.json", {**now, "shows": None})  # Until this has come to its end.
    if not now["shows"]:
        shutil.rmtree(folder, ignore_errors=True)
    _show(folder, old, new)
    _store(f"{path}/view.json", {**now, "is_laid_out": True, "shows": now["at"]})
    _sweep()


def _show(folder: str, old: Tree, new: Tree) -> None:
    """Change a folder that shows the files `old` so that it shows the files `new`.

    For OverlayFS, these files belong to a layer above `/mc/data`, and have only what is not the content. That is where
    the attribute `redirect` leads, and `metacopy` says so."""
    os.makedirs(folder, exist_ok=True)
    stays = {name for name in old.keys() & new.keys() if (old[name], old[name].time) == (new[name], new[name].time)}
    for name in old.keys() - stays:
        os.unlink(f"{folder}/{name}")
    folders, needed = trees.folders_of(old), trees.folders_of(new)
    for name in sorted(folders - needed, reverse=True):
        os.rmdir(f"{folder}/{name}")
    for name in sorted(needed - folders):
        os.mkdir(f"{folder}/{name}")
    for name in sorted(new.keys() - stays):
        file = new[name]
        if file.link is not None:
            os.symlink(file.link, f"{folder}/{name}")
        else:
            mode = 0o755 if file.executable else 0o644
            made = os.open(f"{folder}/{name}", os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
            os.ftruncate(made, file.size)
            os.setxattr(made, "trusted.overlay.metacopy", b"")
            os.setxattr(made, "trusted.overlay.redirect", f"/{name_of(file.hash)}".encode())
            os.close(made)
        os.utime(f"{folder}/{name}", ns=(file.time, file.time), follow_symlinks=False)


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


def _is_too_deep(folder: os.DirEntry[str]) -> bool:
    """Linux opens nothing by a name of more than 4,096 bytes, and some places are longer than this one."""
    return len(os.fsencode(folder.path)) > 3800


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
            if is_folder and (only is None or name in only) and not _is_too_deep(entry):
                waiting.append(f"{name}/")


def _forget_attributes(path: str) -> None:
    for attribute in os.listxattr(path, follow_symlinks=False):
        os.removexattr(path, attribute, follow_symlinks=False)


def _is_opaque(folder: str) -> bool:
    return OPAQUE in os.listxattr(folder) and os.getxattr(folder, OPAQUE) == b"y"


def _paths(folder: str) -> list[str]:
    return [entry.path for entry in os.scandir(folder)] if os.path.isdir(folder) else []


def _new_folder(name: str) -> str:
    """An empty folder in which something is made. A try that was cut off may have left one."""
    path = f"{WORK}/{name}"
    _discard(path)
    os.mkdir(path)
    return path


def _discard(path: str) -> None:
    """Take a folder out of the way at once. `_sweep` deletes it."""
    os.makedirs(TRASH, exist_ok=True)
    with contextlib.suppress(FileNotFoundError):
        os.rename(path, f"{TRASH}/{uuid.uuid4().hex}")


def _sweep(*folders: str) -> None:
    """Delete these folders and what was discarded, and do not wait for that."""
    old = [*folders, *_paths(TRASH)]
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


def _about_disk() -> str:
    """Why nothing more fits, for a person, with the largest file or folder that an agent made."""
    du = subprocess.run(["du", "-xka0", "--max-depth=5", TOP], capture_output=True, check=False)
    made = [(int(size), name) for size, name in re.findall(rb"(\d+)\t[^\0]*/up/([^/\0]+)\0", du.stdout)]
    files = itertools.chain(*(MC.read(Path(path).stem)[1].values() for path in _paths(COMMITS)))
    made += [(file.size >> 10, os.fsencode(file.name)) for file in files if file]
    size, name = max(made, default=(0, b""))
    total = shutil.disk_usage(TOP).total
    return f"its disk of {total / 1e9:.1f} GB is full, and {os.fsdecode(name)!r} has {size * 1024 / 1e9:.1f} GB of that"


def _load(path: str) -> Any:
    try:
        with open(path, "rb") as file:
            return json.load(file)
    except FileNotFoundError:
        return None


def _store(path: str, value: Any) -> None:
    """Replace a file. Also a machine that breaks down leaves the old or the new one."""
    new = f"{WORK}/{uuid.uuid4().hex}"
    with open(new, "w") as file:
        json.dump(value, file)
        file.flush()
        os.fsync(file.fileno())
    os.replace(new, path)


def _run(command: Sequence[str]) -> None:
    """Run a command to its end."""
    # What it says goes to a file without a name, because what it leaves running may hold that open.
    with tempfile.TemporaryFile("w+", dir=RUN) as said:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=said, stderr=said, close_fds=False, check=False)
        if done.returncode:
            said.seek(0)
            raise RuntimeError(f"{' '.join(command[:4])}: {said.read()[-2000:]}")


OPERATIONS = {
    each.__name__: each
    for each in (
        *(prepare, name_safe, take, lacks, contents, lay_out, discard, describe),
        *(open_view, move, close, stop, commit),
    )
}


def main() -> None:
    """The request is JSON, after a line with its length."""
    os.umask(0o022)
    line = b""
    while not line.endswith(b"\n"):
        line += os.read(0, 1) or sys.exit("no request came")
    given = bytearray()
    while len(given) < int(line):
        given += os.read(0, int(line) - len(given)) or sys.exit("a part of the request got lost")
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
        if new := request.pop("new", None):
            take(**new)
        answer = OPERATIONS[operation](**request)
    except Problem as problem:
        answer = {"problem": problem.kind, "text": str(problem)}
    except Exception:
        text = traceback.format_exc()
        is_full = os.strerror(errno.ENOSPC) in text
        answer = {"problem": "full", "text": _about_disk()} if is_full else {"problem": "bug", "text": text}
    print(json.dumps(answer))
