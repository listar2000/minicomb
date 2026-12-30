"""The history of an item, on the machine that holds it. `layers.py` sends this file there, with `patterns.py`, and
calls it as root. It needs Python 3.9 and nothing that is not in the standard library.

Each call is one process, which reads what to do from its standard input and prints an answer. Any call may be killed at
any moment and made again: whatever others can see appears by one `rename`.

    /mc/commits/<id>/       one commit, which never changes
        own/                the files that it changed
        about.json          its parent, and a list of what it changed
    /mc/safe.json           the commits that were complete when the last save began
    /mc/views/<id>/         one view
        workspace/files/    what it shows of its commit, each file one more name of the one in `own`
        workspace/up/       what its turn changed
        system/up/          what it changed outside of the workspace
    /mc/run/, /mc/stage/    locks, and what is being made

So making a commit costs as much as it changes, and showing one as much as there is to see. OverlayFS never writes to
what is under a view, and nothing else here writes to a file that is in a commit.

The commands of a turn run in a box, a container that `crun` makes. When the turn ends, the box ends with everything in
it. Nothing here looks for processes.
"""

from __future__ import annotations

import base64
import contextlib
import errno
import fcntl
import functools
import hashlib
import heapq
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
import traceback
import uuid
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from typing import Any, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from patterns import covers  # ty: ignore[import-not-found]

TOP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
"""`/mc`. This file is in `helper/` there."""
COMMITS, VIEWS, RUN, STAGE, TRASH = (f"{TOP}/{name}" for name in ("commits", "views", "run", "stage", "trash"))
SAFE, FIRST, SETTINGS = (f"{TOP}/{name}.json" for name in ("safe", "first", "settings"))
CRUN = ["/usr/local/lib/minicomb/crun", "--cgroup-manager=cgroupfs", f"--root={RUN}/crun"]

MANY = 2000
"""More changed files than this are not in the answer, because the program asks for them only if it needs them."""
PIECE = 1 << 20
SECRET = b"[secret]"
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
ALL_RIGHTS = (
    f"{RIGHTS} AUDIT_CONTROL AUDIT_READ BLOCK_SUSPEND BPF CHECKPOINT_RESTORE DAC_READ_SEARCH IPC_LOCK IPC_OWNER LEASE "
    "LINUX_IMMUTABLE MAC_ADMIN MAC_OVERRIDE MKNOD NET_ADMIN NET_BROADCAST PERFMON SYSLOG SYS_ADMIN SYS_BOOT SYS_MODULE "
    "SYS_NICE SYS_PACCT SYS_PTRACE SYS_RAWIO SYS_RESOURCE SYS_TIME SYS_TTY_CONFIG WAKE_ALARM"
)
"""In a view that is `privileged`, as with that of Docker."""
MASKED = ["/proc/kcore", "/proc/keys", "/proc/timer_list", "/sys/firmware"]
READ_ONLY = ["/proc/bus", "/proc/fs", "/proc/irq", "/proc/sys", "/proc/sysrq-trigger"]
REFUSED = {
    "defaultAction": "SCMP_ACT_ALLOW",
    "architectures": [f"SCMP_ARCH_{name}" for name in ("X86_64", "X86", "X32", "AARCH64", "ARM")],
    "syscalls": [
        {"names": ["keyctl", "add_key", "request_key", "syslog"], "action": "SCMP_ACT_ERRNO"},
        {"names": ["socket"], "action": "SCMP_ACT_ERRNO", "args": [{"index": 0, "value": 40, "op": "SCMP_CMP_EQ"}]},
        # In a program of 32 bits, the rule above would refuse every socket. What Linux logs, it does.
        {"names": ["socketcall"], "action": "SCMP_ACT_LOG"},
    ],
}
"""What Linux does not keep apart for a box: its keys, its log, and with `AF_VSOCK` (40), the ports of the machine."""
COMMAND = 'IFS= read -rd "" command; eval "$command"'
"""Runs the command that it reads up to a NUL. What follows is the command's own input."""
TIMED_OUT = 124
MOST_PROCESSES = 16_384
"""How many processes and threads a view may have, so that others can still start some. It is half of what Linux allows
a whole machine by default, and far more than any honest build has."""
MOST_OPEN_FILES = 1 << 20
"""How many files a process may have open, as in a container of Docker. Some machines allow 1,024, too few for a
server."""

Entry = list[Any]
"""A file or link: the SHA-256 of its content, its size, whether it can be executed, and for a link, where it leads."""
Tree = dict[str, Entry]
Index = dict[str, Optional[Entry]]  # noqa: UP045
"""What a commit changes. None means that the file is gone."""


class Problem(Exception):
    """Something that `layers.py` turns into an error of minicomb, by its `kind`."""

    def __init__(self, kind: str, text: str) -> None:
        super().__init__(text)
        self.kind = kind


# The machine


def prepare(settings: str) -> dict[str, Any]:
    """Make the machine ready, before anything else is asked of it. If it was made from a save, only the commits that
    were complete when the save began stay."""
    _check_tools()
    safe = set(_load(SAFE) or [])
    for folder in (VIEWS, RUN, STAGE, *(f"{COMMITS}/{id}" for id in _ids(COMMITS) if id not in safe)):
        _discard(folder)
    for folder in (COMMITS, VIEWS, RUN, STAGE, TRASH):
        os.makedirs(folder, exist_ok=True)
    _sweep()
    if not os.path.exists(SETTINGS):
        _store(SETTINGS, settings)
    try:
        _prepare_networks()
        _try_box()
    except (OSError, RuntimeError) as error:
        raise Problem("machine", str(error)) from error
    return {"commits": sorted(safe), "first": _load(FIRST), "settings": _load(SETTINGS)}


def _check_tools() -> None:
    missing = [tool for tool in ("bash", "ip", "iptables", "mount", "unshare", CRUN[0]) if not shutil.which(tool)]
    if missing:
        raise Problem("image", f"has no {' and no '.join(map(os.path.basename, missing))}")


def _prepare_networks() -> None:
    with open("/proc/sys/net/ipv4/ip_forward", "w") as setting:
        setting.write("1")
    _run(["iptables", "-w", "-P", "FORWARD", "ACCEPT"])  # Docker sets it to DROP, if it has started here before.
    _rule("nat", "POSTROUTING", "-s", "10.77.0.0/16", "!", "-o", "mc+", "-j", "MASQUERADE")
    _rule("filter", "FORWARD", "-i", "mc+", "-o", "mc+", "-j", "DROP")


def _try_box() -> None:
    """Start the box of an empty view and end it, so that a machine where that fails is refused at once."""
    view = uuid.uuid4().hex
    shown = {"at": None, "folder": ".", "sees": None, "writes": None, "evidence": [], "reading": {}}
    _make_view(view, {**shown, "memory_mb": 64, "privileged": False})
    _start(view, 1)
    close(view)


def _rule(table: str, chain: str, *rule: str) -> None:
    command = ["iptables", "-w", "-t", table]
    if subprocess.run([*command, "-C", chain, *rule], capture_output=True, check=False).returncode:
        _run([*command, "-A", chain, *rule])


def name_safe() -> dict[str, Any]:
    """Call this before each save. What it returns is what a machine made from the save will have."""
    with _locked("safe"):  # Whoever asks again waits, so that the last list is the longest.
        with _locked("commits"):  # So none is without its parent.
            commits = _ids(COMMITS)
        _run(["sync", "--file-system", TOP])
        _store(SAFE, commits)
        _run(["sync", SAFE, TOP])
    return {"commits": commits}


# Commits


def make(
    commits: Sequence[Mapping[str, Any]],
    blobs: Mapping[str, str],
    uploaded: str | None,
    first: Mapping[str, str] | None,
) -> dict[str, Any]:
    """Make commits, each from its `parent` and the files that differ, `changed`. For some of them, `sources` names a
    commit and a file in it with this content. The other contents are in `blobs`, or under their hashes in `uploaded`,
    a folder in `/mc/stage`."""
    given = _new_folder(uuid.uuid4().hex)
    for hash, content in blobs.items():
        with open(f"{given}/{hash}", "xb") as file:
            file.write(base64.b64decode(content))
    folders = [given, *([f"{STAGE}/{uploaded}"] if uploaded else [])]
    unused = {hash: f"{folder}/{hash}" for folder in folders for hash in _ids(folder)}
    if any(_hash(place) != hash for hash, place in unused.items()):
        raise Problem("lost", "a part of an upload got lost on its way")
    places = dict(unused)
    for commit in commits:
        files = {name: entry for name, entry in commit["changed"].items() if entry and entry[3] is None}
        # The first file with a content gets what was given, and the others copies, also when this is asked again.
        given_to = {name for name, entry in files.items()
                    if name not in commit["sources"] and unused.pop(entry[0], None)}  # fmt: skip
        with _locked(commit["id"]):
            if os.path.exists(f"{COMMITS}/{commit['id']}"):
                continue
            stage, sources = _new_folder(commit["id"]), {}
            for name, entry in files.items():
                there, mode = commit["sources"].get(name), 0o755 if entry[2] else 0o644
                source = _place(*there) if there else places[entry[0]]
                if name in given_to:
                    os.chmod(source, mode)
                # A file has the same name in all commits. If it had two in one, a change of one would change the other.
                elif not there or there[1] != name or stat.S_IMODE(os.lstat(source).st_mode) != mode:
                    copy = f"{given}/copy-{uuid.uuid4().hex}"
                    _copy(source, copy, mode)
                    source = copy
                sources[name] = source
            _build(stage, commit["parent"], commit["changed"], sources)
            _put_in_place(stage, commit["id"])
    if first:
        with _locked("first"):
            _store(FIRST, first)
    for folder in folders:
        _discard(folder)
    _sweep()
    return {}


def list_files(commit: str) -> dict[str, Any]:
    return {"files": _tree(commit)}


def everything() -> dict[str, Any]:
    """All commits, each with its parent and what it changed."""
    return {"commits": {id: _about(id) for id in _ids(COMMITS)}}


def contents(files: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    """The contents with these hashes, each of which a file of a commit has."""
    found = {}
    for hash, (commit, name) in files.items():
        with open(_place(commit, name), "rb") as file:
            found[hash] = base64.b64encode(file.read()).decode()
    return {"contents": found}


def lay_out(files: Mapping[str, Sequence[str]], folder: str) -> dict[str, Any]:
    """The same as files in a folder in `/mc/stage`, to be downloaded. Whoever asks removes it with `discard`."""
    _discard(f"{STAGE}/{folder}")
    _fill(f"{STAGE}/{folder}", {hash: _place(*there) for hash, there in files.items()}, {})
    return {}


def discard(folder: str) -> dict[str, Any]:
    _discard(f"{STAGE}/{folder}")
    _sweep()
    return {}


@functools.lru_cache(None)
def _about(commit: str) -> dict[str, Any]:
    return _load(f"{COMMITS}/{commit}/about.json")


def _line(commit: str | None) -> list[str]:
    """This commit and those that it came from, the oldest first."""
    line = []
    while commit:
        line.append(commit)
        commit = _about(commit)["parent"]
    return line[::-1]


def _tree(commit: str | None) -> Tree:
    """All files of a commit."""
    files: Index = {}
    for each in _line(commit):
        files.update(_about(each)["changed"])
    return {name: entry for name, entry in files.items() if entry}


@functools.lru_cache(None)
def _owners(commit: str | None) -> dict[str, str]:
    """Which commit changed each file last."""
    owners: dict[str, str] = {}
    for each in _line(commit):
        owners.update(dict.fromkeys(_about(each)["changed"], each))
    return owners


def _place(commit: str | None, name: str) -> str:
    """Where a file of a commit is."""
    return f"{COMMITS}/{_owners(commit)[name]}/own/{name}"


def _build(stage: str, parent: str | None, changed: Index, sources: Mapping[str, str]) -> None:
    """Make a commit in the folder `stage`. `sources` says where the contents of the changed files are. What is there
    becomes a file of the commit, so nobody may change it any more."""
    new = {name: entry[3] for name, entry in changed.items() if entry}
    links = {name: to for name, to in new.items() if to is not None}
    _fill(f"{stage}/own", {name: sources[name] for name in new.keys() - links}, links)
    _store(f"{stage}/about.json", {"parent": parent, "changed": changed})


def _fill(folder: str, files: Mapping[str, str], links: Mapping[str, str]) -> None:
    """Make a folder with these files, each one more name of the file or link at that place, and with new links."""
    for name in ("", *sorted(_folders_of((*files, *links)))):
        os.mkdir(f"{folder}/{name}")
    for name in sorted(files):  # One folder after the other is three times as fast.
        os.link(files[name], f"{folder}/{name}", follow_symlinks=False)
    for name, to in links.items():
        os.symlink(to, f"{folder}/{name}")


def _put_in_place(stage: str, id: str) -> None:
    with _locked("commits"):
        os.rename(stage, f"{COMMITS}/{id}")


def _copy(source: str, to: str, mode: int) -> None:
    """Copy a file with its holes and its times."""
    with open(source, "rb") as old, open(to, "xb") as new:
        status, at = os.fstat(old.fileno()), 0
        while at < status.st_size:
            try:
                at = os.lseek(old.fileno(), at, os.SEEK_DATA)
            except OSError:  # Nothing but a hole is left.
                break
            end = os.lseek(old.fileno(), at, os.SEEK_HOLE)
            while at < end and (count := os.copy_file_range(old.fileno(), new.fileno(), end - at, at, at)):
                at += count
        new.truncate(status.st_size)
        os.fchmod(new.fileno(), mode)
        os.utime(new.fileno(), ns=(status.st_atime_ns, status.st_mtime_ns))


# Views


def open_view(view: str, spec: Mapping[str, Any]) -> dict[str, Any]:
    """Open a view that `spec` describes: `at`, `sees`, `writes`, `evidence`, `folder`, `memory_mb`, `privileged`, and
    `reading`, which has a commit and a folder of it for each name."""
    with _locked(view):
        if not os.path.exists(f"{VIEWS}/{view}"):
            for commit, folder in ((spec["at"], spec["folder"]), *spec["reading"].values()):
                _check_folder(commit, folder)
            _make_view(view, spec)
    return {}


def _make_view(view: str, spec: Mapping[str, Any]) -> None:
    stage = _new_folder(view)
    for folder in ("workspace", "system", *map(str, range(len(spec["reading"])))):
        for part in ("up", "all"):
            os.makedirs(f"{stage}/{folder}/{part}")
    for number, (commit, folder) in enumerate(spec["reading"].values()):
        _fill(f"{stage}/{number}/files", _files_in(commit, folder), {})
    for hidden in filter(os.path.exists, HIDDEN):
        os.makedirs(os.path.dirname(f"{stage}/system/up{hidden}"), exist_ok=True)
        os.mknod(f"{stage}/system/up{hidden}", stat.S_IFCHR, 0)
    os.mkdir(f"{stage}/docker")
    _new_network(view)
    _store(f"{stage}/view.json", {**spec, "is_laid_out": False, "over": 0, "answers": {}})
    os.rename(stage, f"{VIEWS}/{view}")


def _files_in(commit: str | None, folder: str) -> dict[str, str]:
    """Where each file in a folder of a commit is, by its name in that folder."""
    top = "" if folder == "." else f"{folder}/"
    return {name[len(top) :]: _place(commit, name) for name in _tree(commit) if name.startswith(top)}


def move(view: str, to: str, box: int) -> dict[str, Any]:
    """Show another commit from the next command on."""
    with _locked(view):
        _end_turn(view, box)
        _finish_commit(view)
        now = _load(f"{VIEWS}/{view}/view.json")
        _check_folder(to, now["folder"])
        _store(f"{VIEWS}/{view}/view.json", {**now, "at": to, "is_laid_out": False})
    return {}


def close(view: str) -> dict[str, Any]:
    with _locked(view):
        now = _load(f"{VIEWS}/{view}/view.json")
        if now:
            _run([*CRUN, "delete", "--force", view])
            _end_network(view)
            _discard(f"{VIEWS}/{view}")
            _sweep()
    return {}


def commit(view: str, id: str, box: int, keys: Sequence[str]) -> dict[str, Any]:
    """End the turn, which ran in `box`, and make the commit `id` of what is kept of it."""
    with _locked(view):
        now = _load(f"{VIEWS}/{view}/view.json")
        if id not in now["answers"]:
            _end_turn(view, box)
            _finish_commit(view)
            now = _load(f"{VIEWS}/{view}/view.json")
        if id not in now["answers"]:
            _decide(view, now, id, [key.encode() for key in keys])
            _finish_commit(view)
            now = _load(f"{VIEWS}/{view}/view.json")
        return now["answers"][id]


def _decide(view: str, now: Mapping[str, Any], id: str, keys: Sequence[bytes]) -> None:
    """Sort what the turn left, and write down what becomes of it. Until that is written, nothing is changed that a
    second try would not find as it was."""
    up, top = f"{VIEWS}/{view}/workspace/up", "" if now["folder"] == "." else f"{now['folder']}/"
    tree = _tree(now["at"])
    before = {name[len(top) :]: entry for name, entry in tree.items() if name.startswith(top)}
    shown, writes = _shown(before, now), _patterns(now["writes"])
    files, others, gone = _changes(up, shown)
    outside = {name for name in before if not covers(writes, name)}
    outside_folders = _folders_of(outside)

    stage = _new_folder(id)
    os.mkdir(f"{stage}/clean")
    put_back = [name for name in gone if name in outside]
    left_out = [name for name in others if not (name in outside and name in shown)]
    kept: dict[str, tuple[Entry, str, str]] = {}
    for name, status in files.items():
        source = f"{up}/{name}"
        if name in outside and name in shown:
            if _is_changed(source, status, before[name]):
                put_back.append(name)
        elif name in outside or not covers(writes, name) or _is_in_the_way(name, outside, outside_folders):
            left_out.append(name)
        else:
            source, entry = _cleaned(source, status, keys, f"{stage}/clean/{len(kept)}")
            kept[_clean(name, keys)] = entry, source, name
    for name in [name for name, (_, _, old) in kept.items() if name != old]:
        others_now = (before.keys() - set(gone) | outside | kept.keys()) - {name}
        if _is_in_the_way(name, others_now, _folders_of(others_now)):
            left_out.append(kept.pop(name)[2])

    changed: Index = {top + name: entry for name, (entry, _, _) in kept.items() if before.get(name) != entry}
    changed.update({top + name: None for name in gone if name not in outside and name not in kept})
    sources = {top + name: source for name, (_, source, _) in kept.items() if top + name in changed}
    if changed:
        _build(stage, now["at"], changed, _own(sources, changed, f"{stage}/clean"))
        shutil.rmtree(f"{stage}/clean")
    answer = {
        "commit": id if changed else now["at"],
        "changed": _names([name[len(top) :] for name in changed]),
        "added": _names([name[len(top) :] for name in changed if name not in tree]),
        "deleted": _names([name[len(top) :] for name, entry in changed.items() if not entry]),
        "put_back": _names(put_back),
        "left_out": _names(left_out),
        "files": changed if len(changed) <= MANY else None,
    }
    decision = {"id": id, "answer": answer, "beside": left_out}
    _store(f"{VIEWS}/{view}/decision.json", decision)


def _finish_commit(view: str) -> None:
    """Do what the last `_decide` wrote down, if that has not been done to its end."""
    path = f"{VIEWS}/{view}"
    decision = _load(f"{path}/decision.json")
    if not decision:
        return
    id, answer = decision["id"], decision["answer"]
    now = _load(f"{path}/view.json")
    if id not in now["answers"]:  # Else it was killed after that, and what is there now is of a later turn.
        if answer["commit"] == id and not os.path.exists(f"{COMMITS}/{id}"):
            _put_in_place(f"{STAGE}/{id}", id)
        _leave_only(f"{path}/workspace/up", decision["beside"])
        _store(f"{path}/view.json", {**now, "at": answer["commit"], "is_laid_out": False, "answers": {id: answer}})
    os.unlink(f"{path}/decision.json")
    _discard(f"{STAGE}/{id}")
    _sweep()


def _changes(folder: str, shown: Collection[str]) -> tuple[dict[str, os.stat_result], list[str], list[str]]:
    """What a turn did, from what it changed: the files and links that it wrote, what else it made, such as pipes,
    and which files it removed of those that were `shown`."""
    files: dict[str, os.stat_result] = {}
    others: list[str] = []
    covering = set[str]()
    for name, entry in _walk(folder) if os.path.isdir(folder) else ():
        status = entry.stat(follow_symlinks=False)
        if stat.S_ISDIR(status.st_mode):
            if name in shown or _is_opaque(entry.path):
                covering.add(name)
            continue
        covering.add(name)
        if stat.S_ISREG(status.st_mode) or stat.S_ISLNK(status.st_mode):
            files[name] = status
        elif not (stat.S_ISCHR(status.st_mode) and status.st_rdev == 0):
            others.append(name)
    return files, others, [name for name in shown if name not in files and _is_in_the_way(name, covering, covering)]


def _is_changed(path: str, status: os.stat_result, before: Entry) -> bool:
    if stat.S_ISLNK(status.st_mode):
        return before[3] != os.readlink(path)
    if before[3] is not None or before[1:3] != [status.st_size, bool(status.st_mode & 0o100)]:
        return True
    return before[0] != _hash(path)


def _cleaned(path: str, status: os.stat_result, keys: Sequence[bytes], copy: str) -> tuple[str, Entry]:
    """What a commit gets of a file or link: where its content is, and what it is. If a key is in it, that is a `copy`
    without the key."""
    if stat.S_ISLNK(status.st_mode):
        target = _clean(os.readlink(path), keys)
        return path, [hashlib.sha256(os.fsencode(target)).hexdigest(), len(os.fsencode(target)), False, target]
    is_executable = bool(status.st_mode & 0o100)
    found = set[bytes]()
    hash = _hash(path, keys, found)
    if found:
        source = path
        for number, key in enumerate(key for key in keys if key in found):
            _replace(source, f"{copy}.{number}", key)
            source = f"{copy}.{number}"
        os.chmod(source, 0o755 if is_executable else 0o644)
        return source, [_hash(source), os.path.getsize(source), is_executable, None]
    return path, [hash, status.st_size, is_executable, None]


def _clean(text: str, keys: Sequence[bytes]) -> str:
    content = os.fsencode(text)
    for key in keys:
        content = content.replace(key, SECRET)
    return os.fsdecode(content)


def _replace(source: str, to: str, key: bytes) -> None:
    """Copy a file with `[secret]` in place of a key, a piece at a time."""
    rest = b""
    with open(source, "rb") as old, open(to, "wb") as new:
        while piece := old.read(PIECE):
            *before, rest = (rest + piece).split(key)
            new.writelines(part + SECRET for part in before)
            ready = max(len(rest) - len(key) + 1, 0)  # The end may be the start of the key.
            new.write(rest[:ready])
            rest = rest[ready:]
        new.write(rest)


def _own(sources: Mapping[str, str], changed: Index, copies: str) -> dict[str, str]:
    """The same `sources`, fit to be files of a commit. A file with more than one name is copied, because whoever
    changes it under one name would change it under the others."""
    own = dict(sources)
    for number, (name, source) in enumerate(sources.items()):
        entry, status = changed[name], os.lstat(source)
        if not entry or entry[3] is not None:
            continue
        mode = 0o755 if status.st_mode & 0o100 else 0o644
        if status.st_nlink > 1:
            own[name] = f"{copies}/own-{number}"
            _copy(source, own[name], mode)
        else:
            os.chown(source, 0, 0)
            os.chmod(source, mode)
            _forget_attributes(source)
    return own


def _leave_only(folder: str, names: Sequence[str]) -> None:
    """Remove everything from what a view changed, but not these files and the folders on the way to them."""
    if not names:
        _discard(folder)
        os.makedirs(folder, exist_ok=True)
        return
    staying, folders = set(names), _folders_of(names)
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


def _shown(files: Collection[str], spec: Mapping[str, Any]) -> set[str]:
    lists = {_patterns(some) for some in (spec["sees"], spec["writes"], *spec["evidence"])}
    if None in lists:
        return set(files)
    return {name for name in files if any(covers(patterns, name) for patterns in lists)}


def _patterns(given: Sequence[str] | None) -> tuple[str, ...] | None:
    return None if given is None else tuple(given)


def _check_folder(commit: str, folder: str) -> None:
    """Raise when there is a file or link where a view needs a folder."""
    if folder != ".":
        tree = _tree(commit)
        if folder in tree or any(way in tree for way in _around(folder)):
            raise Problem("file", f"{folder} is not a folder")


# The box of a turn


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


def _end_turn(view: str, box: int) -> None:
    """As `_end`, but not for a question that was asked again and comes after a later turn."""
    _end(view, box)
    if box < _load(f"{VIEWS}/{view}/view.json")["over"]:
        raise Problem("over", "its turn has ended")


def _is_running(view: str) -> bool:
    said = subprocess.run([*CRUN, "state", view], capture_output=True, check=False)
    return not said.returncode and json.loads(said.stdout)["status"] == "running"


def _start(view: str, box: int) -> None:
    """Start a box that shows the view, with what its turn has changed so far."""
    path = f"{VIEWS}/{view}"
    _run([*CRUN, "delete", "--force", view])  # The one before, or what is left of this one if it ended by itself.
    now = _load(f"{path}/view.json")
    if not now["is_laid_out"]:
        _lay_out(f"{path}/workspace", now)
    _store(f"{path}/view.json", {**now, "over": box - 1, "is_laid_out": True})
    shown = {"/workspace": "workspace", **{f"/reading/{name}": str(n) for n, name in enumerate(now["reading"])}}
    commands = [
        _overlay(f"{path}/system", "/"),
        *(_overlay(f"{path}/{folder}", f"{path}/{folder}/files") for folder in shown.values()),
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
    _run(["unshare", "--mount", "bash", "-ec", "\n".join(map(shlex.join, commands))])
    if now["privileged"]:
        _allow_groups(view)


def _allow_groups(view: str) -> None:
    """Let a box make control groups in its own, as Docker does. For that, no process may be directly in that one."""
    commands = """\
cd "$1"; mkdir first
while read -r process < cgroup.procs; do echo "$process" > first/cgroup.procs || true; done
sed 's/^/+/; s/ / +/g' cgroup.controllers > cgroup.subtree_control"""
    _run(["bash", "-ec", commands, "bash", f"/sys/fs/cgroup/mc/{view}"])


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
            # When the programs of a view want more, Linux kills the largest of them, and nothing else.
            "resources": {
                "memory": {"limit": now["memory_mb"] << 20},
                "pids": {"limit": MOST_PROCESSES},
                "devices": [{"allow": is_free, "access": "rwm"}],
            },
            "seccomp": None if is_free else REFUSED,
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


def _lay_out(workspace: str, now: Mapping[str, Any]) -> None:
    """Put what a view shows of its commit under its workspace. What earlier turns left beside the commit gives way."""
    files = _files_in(now["at"], now["folder"])
    shown = _shown(files, now)
    _make_room(f"{workspace}/up", shown, _folders_of(shown))
    _discard(f"{workspace}/files")
    _sweep()
    _fill(f"{workspace}/files", {name: files[name] for name in shown}, {})


def _make_room(folder: str, shown: Collection[str], folders: Collection[str]) -> None:
    """Remove what is where the commit has a file that the view shows, or needs a folder."""
    if os.path.isdir(folder):
        for name, entry in _walk(folder, folders):
            if name in shown and entry.is_dir(follow_symlinks=False):
                _discard(entry.path)
            elif name in shown or (name in folders and not entry.is_dir(follow_symlinks=False)):
                os.unlink(entry.path)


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


def _around(name: str) -> Iterator[str]:
    """The folders that a file is in, from the outermost."""
    end = name.find("/")
    while end > 0:
        yield name[:end]
        end = name.find("/", end + 1)


def _folders_of(names: Iterable[str]) -> set[str]:
    folders: set[str] = set()
    for name in names:
        folder = name
        while (folder := folder.rpartition("/")[0]) and folder not in folders:
            folders.add(folder)
    return folders


def _is_in_the_way(name: str, files: Collection[str], folders: Collection[str]) -> bool:
    """Whether there cannot be a file with this name, because one is where the other needs a folder."""
    return name in folders or any(way in files for way in _around(name))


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
            # Linux opens nothing by a name of more than 4,096 bytes, and some places are longer than this one.
            if is_folder and (only is None or name in only) and len(os.fsencode(entry.path)) < 3800:
                waiting.append(f"{name}/")


def _names(names: Collection[str]) -> dict[str, Any]:
    return {"count": len(names), "first": heapq.nsmallest(100, names)}


def _hash(path: str, keys: Sequence[bytes] = (), found: set[bytes] | None = None) -> str:
    """The SHA-256 of a file. Which of the `keys` are in it goes into `found`."""
    hash, overlap, end = hashlib.sha256(), max(map(len, keys), default=1) - 1, b""
    with open(path, "rb", buffering=0) as file:
        while piece := file.read(PIECE):
            hash.update(piece)
            if found is not None:
                part = end + piece
                found.update(key for key in keys if key in part)
                end = part[len(part) - overlap :] if overlap else b""
    return hash.hexdigest()


def _forget_attributes(path: str) -> None:
    for attribute in os.listxattr(path, follow_symlinks=False):
        os.removexattr(path, attribute, follow_symlinks=False)


def _is_opaque(folder: str) -> bool:
    return OPAQUE in os.listxattr(folder) and os.getxattr(folder, OPAQUE) == b"y"


def _ids(folder: str) -> list[str]:
    return sorted(os.listdir(folder)) if os.path.isdir(folder) else []


def _new_folder(name: str) -> str:
    """An empty folder in which something is made. A try that was cut off may have left one."""
    path = f"{STAGE}/{name}"
    _discard(path)
    os.mkdir(path)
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


def _about_disk() -> str:
    """Why nothing more fits, for a person, with the largest file or folder that an agent made."""
    du = subprocess.run(["du", "-xka0", "--max-depth=5", TOP], capture_output=True, check=False)
    made = re.findall(rb"(\d+)\t[^\0]*/(?:own|up)/([^/\0]+)\0", du.stdout)
    size, name = max(((int(size), os.fsdecode(name)) for size, name in made), default=(0, ""))
    total = shutil.disk_usage(TOP).total
    return f"its disk of {total / 1e9:.1f} GB is full, and {name!r} has {size * 1024 / 1e9:.1f} GB of that"


def _load(path: str) -> Any:
    try:
        with open(path, "rb") as file:
            return json.load(file)
    except FileNotFoundError:
        return None


def _store(path: str, value: Any) -> None:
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


OPERATIONS = {
    each.__name__: each
    for each in (
        *(prepare, name_safe, make, list_files, everything, contents, lay_out, discard),
        *(open_view, move, close, stop, commit),
    )
}


def main() -> None:
    """The request is JSON, after a line with its length."""
    os.umask(0o022)
    line = b""
    while not line.endswith(b"\n"):
        line += os.read(0, 1) or sys.exit("no request came")
    given = b""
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
        answer = OPERATIONS[operation](**request)
    except Problem as problem:
        answer = {"problem": problem.kind, "text": str(problem)}
    except Exception:
        text = traceback.format_exc()
        is_full = os.strerror(errno.ENOSPC) in text
        answer = {"problem": "full", "text": _about_disk()} if is_full else {"problem": "bug", "text": text}
    print(json.dumps(answer))
