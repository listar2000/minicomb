"""The history of an item, on the machine that holds it. `layers.py` sends this file there, with `patterns.py`, and
calls it as root. It needs Python 3.9 and nothing that is not in the standard library.

Each call is one process. It reads what to do from its standard input, and prints an answer that says how to notice when
a part of it got lost. Any call may be killed at any moment and made again: whatever others can see appears by one
`rename`.

    /mc/commits/<id>/       one commit, which never changes
        own/, own.json      the files that it changed, as a layer of OverlayFS and as a list
        merged/, ...        its newest layers as one, if there were too many
        about.json          its parent, and its layers from the oldest to the newest
    /mc/safe.json           the commits that were complete when the last save began
    /mc/views/<id>/         one view: `up` and `system` have what was changed in `/workspace` and elsewhere
    /mc/run/, /mc/stage/    locks, and what is being made

What a commit holds is what the lists say. Layers are only made from them, and nothing is ever read from a layer that
the lists do not name.
"""

from __future__ import annotations

import base64
import bisect
import collections
import contextlib
import ctypes
import fcntl
import functools
import hashlib
import heapq
import itertools
import json
import os
import select
import shutil
import signal
import stat
import subprocess
import sys
import time
import traceback
import uuid
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from typing import Any, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from patterns import covers  # ty: ignore[unresolved-import]

COMMITS, VIEWS, RUN, STAGE, TRASH = "/mc/commits", "/mc/views", "/mc/run", "/mc/stage", "/mc/trash"
SAFE, FIRST, SETTINGS = "/mc/safe.json", "/mc/first.json", "/mc/settings.json"
GROUPS = "/sys/fs/cgroup/mc"

MOST_LAYERS = 16
"""More would make every look at a file slower, and Linux takes only so many."""
MOST_LINKS = 60_000
"""How many names one file may have. The limit of ext4 is 65,000."""
MANY = 2000
"""More changed files than this are not in the answer, because the program asks for them only if it needs them."""
PIECE = 1 << 20
END_LIMIT_S = 60
SECRET = b"[secret]"
OPAQUE = "trusted.overlay.opaque"
"""On a folder in a layer, it hides what older layers have in this folder."""

KEPT_RIGHTS = (0, 1, 3, 4, 5, 6, 7, 8, 10, 13, 18, 29, 31)
"""What root may do in a view, as numbers of `linux/capability.h`: what Docker allows, but no devices. Through the
device of the disk, a view could read what it must not see."""
COMMAND = 'IFS= read -rd "" command; eval "$command"'
"""Runs the command that it reads up to a NUL. What follows is the command's own input."""
TIMED_OUT = 124

Entry = list[Any]
"""A file or link: the SHA-256 of its content, its size, whether it can be executed, and for a link, where it leads."""
Tree = dict[str, Entry]
Index = dict[str, Optional[Entry]]  # noqa: UP045
"""What a layer changes. None means that the file is gone."""


class Problem(Exception):
    """Something that `layers.py` turns into an error of minicomb, by its `kind`."""

    def __init__(self, kind: str, text: str) -> None:
        super().__init__(text)
        self.kind = kind


# The machine


def prepare(settings: str, memory_mb: int) -> dict[str, Any]:
    """Make the machine ready, before anything else is asked of it. If it was made from a save, only the commits that
    were complete when the save began stay. `memory_mb` is what all views together may use. When they want more, Linux
    kills the largest program in them, and nothing else."""
    _check_tools()
    safe = set(_load(SAFE) or [])
    for folder in (VIEWS, RUN, STAGE, *(f"{COMMITS}/{id}" for id in _ids(COMMITS) if id not in safe)):
        _discard(folder)
    for folder in (COMMITS, VIEWS, RUN, STAGE, TRASH):
        os.makedirs(folder, exist_ok=True)
    _sweep()
    if not os.path.exists(SETTINGS):
        _store(SETTINGS, settings)
    for leftover in _ids("/run/netns"):  # They are files of the saved machine, and lead to nothing here.
        subprocess.run(["ip", "netns", "del", leftover], capture_output=True, check=False)
    _write("/proc/sys/net/ipv4/ip_forward", "1")
    ours = "10.77.0.0/16"
    _rule("nat", "POSTROUTING", "-s", ours, "!", "-d", ours, "-j", "MASQUERADE")
    _rule("filter", "FORWARD", "-s", ours, "-d", ours, "-j", "DROP")
    os.makedirs(GROUPS, exist_ok=True)
    for group in (os.path.dirname(GROUPS), GROUPS):
        _write(f"{group}/cgroup.subtree_control", "+cpu +memory")  # So all views have equal shares of the processor.
    _write(f"{GROUPS}/memory.max", str(memory_mb << 20))
    return {"commits": sorted(safe), "first": _load(FIRST), "settings": _load(SETTINGS)}


def _check_tools() -> None:
    missing = [tool for tool in ("bash", "ip", "iptables") if not shutil.which(tool)]
    if missing:
        raise Problem("image", f"has no {' and no '.join(missing)}, and no apt-get to install it")
    with open("/proc/filesystems") as known:
        if "\toverlay\n" not in known.read():
            raise Problem("machine", "has no OverlayFS")


def _rule(table: str, chain: str, *rule: str) -> None:
    command = ["iptables", "-w", "-t", table]
    if subprocess.run([*command, "-C", chain, *rule], capture_output=True, check=False).returncode:
        _run([*command, "-A", chain, *rule])


def name_safe() -> dict[str, Any]:
    """Call this before each save. What it returns is what a machine made from the save will have."""
    commits = _ids(COMMITS)
    top = os.open("/mc", os.O_RDONLY)
    _system("syncfs", top)
    _store(SAFE, commits, sync=True)
    os.fsync(top)
    return {"commits": commits}


# Commits


def make(
    commits: Sequence[Mapping[str, Any]],
    blobs: Mapping[str, str],
    uploaded: str | None,
    first: Mapping[str, str] | None,
) -> dict[str, Any]:
    """Make commits, each from its `parent` and the files that differ, `changed`. For some of them, `sources` names a
    commit and a file in it with this content. The other contents are in `blobs`, or under their hashes in the folder
    `uploaded`."""
    given = _new_folder(uuid.uuid4().hex)
    for hash, content in blobs.items():
        with open(f"{given}/{hash}", "xb") as file:
            file.write(base64.b64decode(content))
    unused = {hash: f"{folder}/{hash}" for folder in (given, uploaded) if folder for hash in _ids(folder)}
    if any(_hash(place) != hash for hash, place in unused.items()):
        raise Problem("lost", "a part of an upload got lost on its way")
    places = dict(unused)
    for commit in commits:
        with _locked(commit["id"]):
            if not os.path.exists(f"{COMMITS}/{commit['id']}"):
                stage, files = _new_folder(commit["id"]), {}
                for name, entry in commit["changed"].items():
                    if entry and entry[3] is None:
                        source = commit["sources"].get(name)
                        files[name] = _place(*source) if source else places[entry[0]]
                        # Two names for one file would be strange to programs: `cp` refuses to copy one to the other.
                        if source[1] != name if source else not unused.pop(entry[0], None):
                            copy = f"{given}/copy-{uuid.uuid4().hex}"
                            _copy(files[name], copy, 0o755 if entry[2] else 0o644)
                            files[name] = copy
                _seal(stage, commit["id"], commit["parent"], commit["changed"], files)
                os.rename(stage, f"{COMMITS}/{commit['id']}")
    if first:
        _store(FIRST, first)
    for folder in (given, uploaded):
        if folder:
            _discard(folder)
    _sweep()
    return {}


def list_files(commit: str) -> dict[str, Any]:
    return {"files": _tree(_layers(commit))}


def everything() -> dict[str, Any]:
    """All commits, each with its parent and what it changed."""
    return {
        "commits": {id: {"parent": _load(f"{COMMITS}/{id}/about.json")["parent"], "changed": _index(f"{id}/own")}
                    for id in _ids(COMMITS)}
    }  # fmt: skip


def contents(files: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    """The contents with these hashes, each of which a file of a commit has."""
    found = {}
    for hash, (commit, name) in files.items():
        with open(_place(commit, name), "rb") as file:
            found[hash] = base64.b64encode(file.read()).decode()
    return {"contents": found}


def lay_out(files: Mapping[str, Sequence[str]], folder: str) -> dict[str, Any]:
    """The same as files in a folder, to be downloaded. Whoever asks removes the folder with `discard`."""
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder)
    for hash, (commit, name) in files.items():
        _lay([hash, 0, False, None], _place(commit, name), f"{folder}/{hash}")
    return {}


def discard(folder: str) -> dict[str, Any]:
    _discard(folder)
    _sweep()
    return {}


def _layers(commit: str) -> list[str]:
    """What a commit is made of, from the oldest to the newest."""
    return _load(f"{COMMITS}/{commit}/about.json")["layers"]


@functools.lru_cache(None)
def _index(layer: str) -> Index:
    return _load(f"{COMMITS}/{layer}.json")


def _tree(layers: Iterable[str]) -> Tree:
    """The files that these layers make together."""
    files: Index = {}
    for layer in layers:
        files.update(_index(layer))
    return {name: entry for name, entry in files.items() if entry}


def _places(layers: Iterable[str]) -> dict[str, str]:
    """Where the content of each file is."""
    places: dict[str, str] = {}
    for layer in layers:
        places.update(dict.fromkeys(_index(layer), f"{COMMITS}/{layer}"))
    return places


def _place(commit: str, name: str) -> str:
    return next(f"{COMMITS}/{layer}/{name}" for layer in reversed(_layers(commit)) if name in _index(layer))


def _seal(stage: str, id: str, parent: str | None, changed: Index, files: Mapping[str, str]) -> None:
    """Finish the commit in the folder `stage`: its layer, its list, and what it is made of. `files` says where the
    contents are."""
    layers = _layers(parent) if parent else []
    _build(f"{stage}/own", _tree(layers), changed, files)
    _store(f"{stage}/own.json", changed)
    layers = [*layers, f"{id}/own"]
    if len(layers) > MOST_LAYERS:
        start = _first_to_merge([len(_index(layer)) for layer in layers[:-1]] + [len(changed)])
        above, was = layers[start:-1], _tree(layers[:start])
        merged: Index = {}
        for index in (*map(_index, above), changed):
            merged.update(index)
        merged = {name: entry for name, entry in merged.items() if entry or name in was}
        places = {**_places(above), **dict.fromkeys(changed, f"{stage}/own")}
        _build(f"{stage}/merged", was, merged, {name: f"{places[name]}/{name}" for name in merged})
        _store(f"{stage}/merged.json", merged)
        layers = [*layers[:start], f"{id}/merged"]
    _store(f"{stage}/about.json", {"parent": parent, "layers": layers})


def _first_to_merge(sizes: Sequence[int]) -> int:
    """From which layer on all become one. Large old layers stay, so that each file is moved only a few times."""
    start = len(sizes) - MOST_LAYERS // 2
    total = sum(sizes[start:])
    while start and sizes[start - 1] <= 2 * total:
        start -= 1
        total += sizes[start]
    return start


def _build(layer: str, was: Collection[str], changed: Index, files: Mapping[str, str]) -> None:
    """Make the layer that turns the files `was` into what they are after `changed`."""
    os.mkdir(layer)
    made = {""}

    def make_way(name: str) -> str:
        folder = name.rpartition("/")[0]
        if folder not in made:
            os.makedirs(f"{layer}/{folder}", exist_ok=True)
            made.update((folder, *_around(folder)))
        return f"{layer}/{name}"

    for name, entry in changed.items():
        if entry:
            _lay(entry, files.get(name, ""), make_way(name))
    gone = [name for name, entry in changed.items() if not entry and name in was]
    if gone:
        now = {name for name, entry in changed.items() if entry}
        stays = (name for name in was if name not in changed)
        for name in _tops(gone, _folders_of(itertools.chain(now, stays)), now):
            os.mknod(make_way(name), stat.S_IFCHR, 0)  # This is how a layer says that something is gone.


def _tops(names: Iterable[str], folders: Collection[str], files: Collection[str] = ()) -> set[str]:
    """What has to be hidden so that nothing is left of `names`: whole folders where nothing in them stays. What lies
    under one of the `files` is hidden already."""
    tops: set[str] = set()
    for name in names:
        for way in (*_around(name), name):
            if way in tops or way in files:
                break
            if way not in folders:
                tops.add(way)
                break
    return tops


def _lay(entry: Entry, source: str, to: str) -> None:
    """Make a file or link of a commit, as one more name of `source` if that is possible."""
    if entry[3] is not None:
        os.symlink(entry[3], to)
        return
    mode, status = 0o755 if entry[2] else 0o644, os.lstat(source)
    is_same = (stat.S_IMODE(status.st_mode), status.st_uid, status.st_gid) == (mode, 0, 0)
    if is_same and status.st_nlink < MOST_LINKS:
        os.link(source, to)
    else:
        _copy(source, to, mode)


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
    """Open a view that `spec` describes: `at`, `sees`, `writes`, `evidence`, `folder`, and `reading`, which has a
    commit and a folder of it for each name."""
    with _locked(view):
        if not os.path.exists(f"{VIEWS}/{view}"):
            for commit, folder in ((spec["at"], spec["folder"]), *spec["reading"].values()):
                _check_folder(commit, folder)
            stage = _new_folder(view)
            for folder in ("up", "system/up", "root", "all", *(f"reading/{name}/up" for name in spec["reading"])):
                os.makedirs(f"{stage}/{folder}")
            for name in spec["reading"]:
                os.mkdir(f"{stage}/reading/{name}/all")
            os.mknod(f"{stage}/system/up/mc", stat.S_IFCHR, 0)  # So a view does not see where the views are.
            _store(f"{stage}/view.json", {**spec, "net": _new_network(), "answers": {}})
            os.rename(stage, f"{VIEWS}/{view}")
        if not _first_process(view):
            _start(view)
    return {}


def move(view: str, to: str) -> dict[str, Any]:
    """Show another commit from the next command on."""
    with _locked(view):
        _end(view)
        _finish_commit(view)
        now = _load(f"{VIEWS}/{view}/view.json")
        _check_folder(to, now["folder"])
        _store(f"{VIEWS}/{view}/view.json", {**now, "at": to})
    return {}


def close(view: str) -> dict[str, Any]:
    with _locked(view):
        _end(view)
        now = _load(f"{VIEWS}/{view}/view.json")
        if now:
            subprocess.run(["ip", "netns", "del", f"mc{now['net']}"], capture_output=True, check=False)
            subprocess.run(["ip", "link", "del", f"mc{now['net']}"], capture_output=True, check=False)
            _discard(f"{VIEWS}/{view}")
            os.rmdir(f"{RUN}/networks/{now['net']}")
            _sweep()
    return {}


def kill(view: str, command: str) -> dict[str, Any]:
    """Kill a command and all that it started. If it has not begun yet, it never will."""
    if os.path.exists(f"{VIEWS}/{view}"):
        with contextlib.suppress(FileNotFoundError):  # The turn has ended meanwhile, and the command with it.
            os.makedirs(f"{GROUPS}/{view}/{command}", exist_ok=True)
            _write(f"{GROUPS}/{view}/{command}/cgroup.kill", "1")
    return {}


def commit(view: str, id: str, keys: Sequence[str]) -> dict[str, Any]:
    """End the turn, and make the commit `id` of what is kept of it."""
    with _locked(view):
        now = _load(f"{VIEWS}/{view}/view.json")
        if id not in now["answers"]:
            _end(view)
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
    folder, top = f"{VIEWS}/{view}/up", "" if now["folder"] == "." else f"{now['folder']}/"
    tree = _tree(_layers(now["at"]))
    before = {name[len(top) :]: entry for name, entry in tree.items() if name.startswith(top)}
    shown, writes = _shown(before, now), _patterns(now["writes"])
    files, others, gone = _changes(f"{folder}/{top}", shown)
    outside = {name for name in before if not covers(writes, name)}
    outside_folders = _folders_of(outside)

    stage = _new_folder(id)
    os.mkdir(f"{stage}/clean")
    put_back = [name for name in gone if name in outside]
    left_out = [name for name in others if not (name in outside and name in shown)]
    kept: dict[str, tuple[Entry, str, str]] = {}
    for name, status in files.items():
        source = f"{folder}/{top}{name}"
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
        _seal(stage, id, now["at"], changed, _own(sources, changed, f"{stage}/clean"))
        shutil.rmtree(f"{stage}/clean")
    answer = {
        "commit": id if changed else now["at"],
        "changed": _names([name[len(top) :] for name in changed]),
        "put_back": _names(put_back),
        "left_out": _names(left_out),
        "files": changed if len(changed) <= MANY else None,
    }
    decision = {"id": id, "answer": answer, "beside": [top + name for name in left_out]}
    _store(f"{VIEWS}/{view}/decision.json", decision)


def _finish_commit(view: str) -> None:
    """Do what the last `_decide` wrote down, if that has not been done to its end."""
    path = f"{VIEWS}/{view}"
    decision = _load(f"{path}/decision.json")
    if not decision:
        return
    id, answer = decision["id"], decision["answer"]
    if answer["commit"] == id and not os.path.exists(f"{COMMITS}/{id}"):
        os.rename(f"{STAGE}/{id}", f"{COMMITS}/{id}")
    _leave_only(f"{path}/up", decision["beside"])
    now = _load(f"{path}/view.json")
    _store(f"{path}/view.json", {**now, "at": answer["commit"], "answers": {id: answer}})
    os.unlink(f"{path}/decision.json")
    _discard(f"{STAGE}/{id}")
    _sweep()


def _changes(folder: str, shown: Collection[str]) -> tuple[dict[str, os.stat_result], list[str], list[str]]:
    """What a turn did, from what its layer has: the files and links that it wrote, what else it made, such as pipes,
    and which files it removed of those that were `shown`."""
    files: dict[str, os.stat_result] = {}
    others: list[str] = []
    covering: list[str] = []
    for name, entry in _walk(folder) if os.path.isdir(folder) else ():
        status = entry.stat(follow_symlinks=False)
        if stat.S_ISDIR(status.st_mode):
            if name in shown or _is_opaque(entry.path):
                covering.append(name)
            continue
        covering.append(name)
        if stat.S_ISREG(status.st_mode) or stat.S_ISLNK(status.st_mode):
            files[name] = status
        elif not (stat.S_ISCHR(status.st_mode) and status.st_rdev == 0):
            others.append(name)
    names, gone = sorted(shown), set[str]()
    for name in covering:
        if name in shown:
            gone.add(name)
        start = bisect.bisect_left(names, f"{name}/")
        gone.update(itertools.takewhile(lambda below, top=f"{name}/": below.startswith(top), names[start:]))
    return files, others, [name for name in gone if name not in files]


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
    """The same `sources`, fit to be files of a commit. A file that also has a name which does not go into the commit is
    copied, because whoever changes it under that name would change the commit."""
    own = dict(sources)
    names = [name for name in sources if (entry := changed[name]) and entry[3] is None]
    known = collections.Counter(os.lstat(sources[name]).st_ino for name in names)
    for number, name in enumerate(names):
        source, status = sources[name], os.lstat(sources[name])
        mode = 0o755 if status.st_mode & 0o100 else 0o644
        if known[status.st_ino] < status.st_nlink:
            own[name] = f"{copies}/own-{number}"
            _copy(source, own[name], mode)
        else:
            os.chown(source, 0, 0)
            os.chmod(source, mode)
            for attribute in os.listxattr(source):
                os.removexattr(source, attribute)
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


def _shown(files: Tree, spec: Mapping[str, Any]) -> set[str]:
    lists = {_patterns(spec[kind]) for kind in ("sees", "writes", "evidence")}
    if None in lists:
        return set(files)
    return {name for name in files if any(covers(patterns, name) for patterns in lists)}


def _patterns(given: Sequence[str] | None) -> tuple[str, ...] | None:
    return None if given is None else tuple(given)


def _check_folder(commit: str, folder: str) -> None:
    """Raise when there is a file or link where a view needs a folder."""
    if folder != ".":
        tree = _tree(_layers(commit))
        if folder in tree or any(way in tree for way in _around(folder)):
            raise Problem("file", f"{folder} is not a folder")


# The processes and mounts of a view


def _start(view: str) -> int:
    """Mount what the view shows, and start its first process, which holds it. Return the process."""
    _end(view)  # Another try may have been cut off.
    path = f"{VIEWS}/{view}"
    now = _load(f"{path}/view.json")
    lower = _lower(view, now)
    os.makedirs(f"{GROUPS}/{view}", exist_ok=True)
    if now["folder"] != ".":
        os.makedirs(f"{path}/up/{now['folder']}", exist_ok=True)
    reading, told = os.pipe()
    child = os.fork()
    if not child:
        try:
            _become_first(view, now, lower, told)
        except BaseException:
            os.write(told, traceback.format_exc().encode())
        finally:
            os._exit(1)
    os.close(told)
    os.waitpid(child, 0)
    with open(reading, "rb") as answer:
        said = answer.read().decode()
    if not said.isdecimal():
        raise RuntimeError(f"the view did not start: {said}")
    return int(said)


def _become_first(view: str, now: Mapping[str, Any], lower: Sequence[str], told: int) -> None:
    """Turn this process into the first one of a view, in namespaces of its own. It never ends by itself, and no process
    in the view can end it. All mounts end with it."""
    path = f"{VIEWS}/{view}"
    _write("/proc/self/oom_score_adj", "-1000")
    _write(f"{GROUPS}/{view}/cgroup.procs", "0")
    os.setsid()
    network = os.open(f"/run/netns/mc{now['net']}", os.O_RDONLY)
    nothing = os.open("/dev/null", os.O_RDWR)
    for number in range(3):
        os.dup2(nothing, number)
    _system("setns", network, 0)
    _system("unshare", 0x00020000 | 0x20000000 | 0x08000000)  # Mounts, processes, and shared memory.
    os.closerange(3, told)
    os.closerange(told + 1, 1024)
    if os.fork():
        os._exit(0)
    first = os.open(f"{path}/first", os.O_WRONLY | os.O_CREAT, 0o600)
    fcntl.flock(first, fcntl.LOCK_EX)
    os.truncate(first, 0)
    process = os.readlink("/proc/self").encode()  # Its number outside, because this `/proc` is still the outer one.

    _mount("", "/", "", 0x4000 | 0x40000)  # Nothing that is mounted from here on is seen outside.
    root = f"{path}/root"
    _overlay(root, ["/"], f"{path}/system")
    _overlay(f"{path}/all", lower, path)
    _show(path, root, "workspace", now["folder"])
    for name, (commit, folder) in now["reading"].items():
        _overlay(f"{path}/reading/{name}/all", _paths(_layers(commit)), f"{path}/reading/{name}")
        _show(f"{path}/reading/{name}", root, f"reading/{name}", folder)
    _mount_system(root)
    _system("chdir", root.encode())
    _system("pivot_root", b".", b".")
    _system("umount2", b".", 2)
    _system("chdir", b"/")

    for number in range(1, signal.NSIG):
        with contextlib.suppress(OSError, ValueError):
            signal.signal(number, signal.SIG_DFL)
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)  # So nothing is left of a process that ended.
    os.write(first, process)
    os.write(told, process)
    os.close(told)
    while True:
        signal.pause()


def _show(path: str, root: str, at: str, folder: str) -> None:
    os.makedirs(f"{root}/{at}", exist_ok=True)
    os.makedirs(f"{path}/all/{folder}", exist_ok=True)
    _mount(f"{path}/all/{folder}", f"{root}/{at}", "", 0x1000)


def _mount_system(root: str) -> None:
    """What a program expects of Linux beside files."""
    for folder in ("proc", "sys", "dev"):
        os.makedirs(f"{root}/{folder}", exist_ok=True)
    _mount("proc", f"{root}/proc", "proc", 0xE)
    for place in ("sys", "irq", "bus", "sysrq-trigger"):
        if os.path.exists(f"{root}/proc/{place}"):
            _mount(f"{root}/proc/{place}", f"{root}/proc/{place}", "", 0x1000)
            _mount("", f"{root}/proc/{place}", "", 0x1000 | 0x20 | 0xF)
    for place in ("/sys", "/sys/fs/cgroup"):
        _mount(place, f"{root}{place}", "", 0x1000)
        _mount("", f"{root}{place}", "", 0x1000 | 0x20 | 0xF)
    _mount("tmpfs", f"{root}/dev", "tmpfs", 0x2, "mode=755")
    os.umask(0)
    for name, number in (("null", 3), ("zero", 5), ("full", 7), ("random", 8), ("urandom", 9)):
        os.mknod(f"{root}/dev/{name}", 0o666 | stat.S_IFCHR, os.makedev(1, number))
    os.mknod(f"{root}/dev/tty", 0o666 | stat.S_IFCHR, os.makedev(5, 0))
    for folder, kind, options in (
        ("pts", "devpts", "newinstance,ptmxmode=0666,mode=620"),
        ("shm", "tmpfs", "mode=1777"),
    ):
        os.mkdir(f"{root}/dev/{folder}")
        _mount(kind, f"{root}/dev/{folder}", kind, 0x2, options)
    links = {"ptmx": "pts/ptmx", "fd": "/proc/self/fd", "stdin": "fd/0", "stdout": "fd/1", "stderr": "fd/2"}
    for name, target in links.items():
        os.symlink(target, f"{root}/dev/{name}")
    os.umask(0o022)


def _lower(view: str, now: Mapping[str, Any]) -> list[str]:
    """The layers under what the view changes. If something is hidden, the last of them hides it, or if that is less
    work, one layer has just what is shown. What earlier turns left beside the commit gives way to its files."""
    path, layers = f"{VIEWS}/{view}", _layers(now["at"])
    tree, top = _tree(layers), "" if now["folder"] == "." else f"{now['folder']}/"
    files = {name[len(top) :]: entry for name, entry in tree.items() if name.startswith(top)}
    shown = _shown(files, now)
    folders = _folders_of(shown)
    _make_room(f"{path}/up/{top}", shown, folders)
    if len(shown) == len(files):
        return _paths(layers)
    _discard(f"{path}/shown")
    _sweep()
    hiding = _tops(files.keys() - shown, folders)
    if len(shown) < len(hiding):
        places = _places(layers)
        only: Index = {top + name: files[name] for name in shown}
        _build(f"{path}/shown", set(), only, {name: f"{places[name]}/{name}" for name in only})
        return [f"{path}/shown"]
    for name in hiding:
        os.makedirs(os.path.dirname(f"{path}/shown/{top}{name}"), exist_ok=True)
        os.mknod(f"{path}/shown/{top}{name}", stat.S_IFCHR, 0)
    return [*_paths(layers), f"{path}/shown"]


def _make_room(folder: str, shown: Collection[str], folders: Collection[str]) -> None:
    """Remove what is where the commit has a file that the view shows, or needs a folder."""
    if os.path.isdir(folder):
        for name, entry in _walk(folder, folders):
            if name in shown and entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.path)
            elif name in shown or (name in folders and not entry.is_dir(follow_symlinks=False)):
                os.unlink(entry.path)


def _paths(layers: Iterable[str]) -> list[str]:
    return [f"{COMMITS}/{layer}" for layer in layers]


def _overlay(at: str, lower: Sequence[str], changes: str) -> None:
    """Mount `lower`, from the oldest to the newest layer, with a layer above it for what is changed."""
    work = f"{changes}/work"
    shutil.rmtree(work, ignore_errors=True)
    os.mkdir(work)
    # No feature that would leave something else than files in the layer of a commit. Nothing has to be on the disk
    # before a save, so a program that waits for the disk need not.
    options = "redirect_dir=off,metacopy=off,index=off,volatile"
    _mount(
        "overlay",
        at,
        "overlay",
        0,
        f"{options},lowerdir={':'.join(reversed(lower))},upperdir={changes}/up,workdir={work}",
    )


def _first_process(view: str) -> int | None:
    """The first process of a view, if it is there and ready."""
    with contextlib.suppress(FileNotFoundError), open(f"{VIEWS}/{view}/first") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return int(file.read() or 0) or None
    return None


def _end(view: str) -> None:
    """End every process of a view, and wait until none can write any more."""
    group = f"{GROUPS}/{view}"
    if not os.path.isdir(group):
        return
    _write(f"{group}/cgroup.kill", "1")
    until = time.monotonic() + END_LIMIT_S
    for wait_s in itertools.chain((0.001, 0.002, 0.004, 0.008), itertools.repeat(0.02)):
        with open(f"{group}/cgroup.events") as events:
            if "populated 0" in events.read():
                break
        if time.monotonic() > until:
            raise RuntimeError(f"the processes of a view did not end within {END_LIMIT_S} s")
        time.sleep(wait_s)
    for each in (*(f"{group}/{name}" for name in os.listdir(group) if os.path.isdir(f"{group}/{name}")), group):
        with contextlib.suppress(OSError):  # It may take a moment, and an empty one harms nobody.
            os.rmdir(each)


def run(view: str, command: str, cwd: str, env: Mapping[str, str], timeout_s: float | None) -> int:
    """Run in the view what bash reads next from the standard input of this process, and return its exit code. `command`
    is the name under which `kill` finds it."""
    group = f"{GROUPS}/{view}/{command}"
    # The new process keeps the lock until it has become bash, so no turn ends while it is on its way into the view.
    with _locked(view):
        first = _first_process(view) or _start(view)
        spaces = [os.open(f"/proc/{first}/ns/{kind}", os.O_RDONLY) for kind in ("pid", "net", "ipc", "mnt")]
        os.mkdir(group)
        _system("setns", spaces[0], 0)  # This is for the processes that this one starts.
        child = os.fork()
        if not child:
            try:
                _become_command(group, spaces[1:], cwd, env)
            except BaseException as error:
                os.write(2, f"{type(error).__name__}: {error}\n".encode())
            finally:
                os._exit(126)
    waiting = select.poll()
    waiting.register(os.pidfd_open(child), select.POLLIN)
    is_done = waiting.poll(None if timeout_s is None else max(timeout_s, 0) * 1000)
    if not is_done:
        kill(view, command)
    code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    with contextlib.suppress(OSError):  # It stays while something that the command started goes on.
        os.rmdir(group)
    return TIMED_OUT if not is_done else code if code >= 0 else 128 - code


def _become_command(group: str, spaces: Iterable[int], cwd: str, env: Mapping[str, str]) -> None:
    _write(f"{group}/cgroup.procs", "0")
    os.setsid()
    for space in spaces:
        _system("setns", space, 0)
    os.chdir(cwd)  # noqa: TID251 (this is a process of its own)
    for right in range(64):
        if right not in KEPT_RIGHTS:
            with contextlib.suppress(OSError):  # This Linux knows fewer.
                _system("prctl", 24, right, 0, 0, 0)
    for number in (signal.SIGPIPE, signal.SIGXFSZ):  # Python ignores these, and a program would too.
        signal.signal(number, signal.SIG_DFL)
    os.execvpe("bash", ["bash", "-c", COMMAND], {"HOME": "/root", **os.environ, **env})


def _new_network() -> int:
    """A network of its own for a view, with ports of its own and a way out through the machine's."""
    os.makedirs(f"{RUN}/networks", exist_ok=True)
    number = 1
    while not _is_new(f"{RUN}/networks/{number}"):
        number += 1
    outer, inner = (f"10.77.{number // 64}.{number % 64 * 4 + end}" for end in (1, 2))
    name = f"mc{number}"
    _run(["ip", "netns", "add", name])
    _run(
        ["ip", "-batch", "-"],
        f"link add {name} type veth peer name eth0 netns {name}\naddr add {outer}/30 dev {name}\nlink set {name} up\n",
    )
    _run(
        ["ip", "-n", name, "-batch", "-"],
        f"addr add {inner}/30 dev eth0\nlink set lo up\nlink set eth0 up\nroute add default via {outer}\n",
    )
    return number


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
            if is_folder and (only is None or name in only) and os.path.isdir(entry.path):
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


def _is_opaque(folder: str) -> bool:
    return OPAQUE in os.listxattr(folder) and os.getxattr(folder, OPAQUE) == b"y"


def _is_new(folder: str) -> bool:
    """Whether this call has made the folder, and not another one."""
    with contextlib.suppress(FileExistsError):
        os.mkdir(folder)
        return True
    return False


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
        yield


def _load(path: str) -> Any:
    try:
        with open(path, "rb") as file:
            return json.load(file)
    except FileNotFoundError:
        return None


def _store(path: str, value: Any, sync: bool = False) -> None:
    with open(f"{path}.new", "w") as file:
        json.dump(value, file)
        if sync:
            file.flush()
            os.fsync(file.fileno())
    os.replace(f"{path}.new", path)


def _write(path: str, text: str) -> None:
    with open(path, "w") as file:
        file.write(text)


def _run(command: Sequence[str], given: str = "") -> None:
    done = subprocess.run(command, input=given, capture_output=True, text=True, check=False)
    if done.returncode:
        raise RuntimeError(f"{' '.join(command)}: {done.stderr.strip()}")


def _system(name: str, *arguments: int | bytes | None) -> None:
    """A call of Linux that Python does not have."""
    given = [ctypes.c_ulong(each) if isinstance(each, int) else each for each in arguments]
    if getattr(_LIBC, name)(*given) < 0:
        number = ctypes.get_errno()
        raise OSError(number, f"{name}{arguments}: {os.strerror(number)}")


_LIBC = ctypes.CDLL(None, use_errno=True)


def _mount(source: str, at: str, kind: str, flags: int, options: str = "") -> None:
    _system("mount", *(os.fsencode(text) or None for text in (source, at, kind)), flags, options.encode() or None)


OPERATIONS = {
    each.__name__: each
    for each in (
        *(prepare, name_safe, make, list_files, everything, contents, lay_out, discard),
        *(open_view, move, close, kill, commit),
    )
}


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
            end = f"{run(**request):03}"
        except Exception as error:
            end = f"{type(error).__name__}: {error}"
        # Without this, whoever asked knows that this process was killed, and not the command.
        os.write(2, f"{mark}{end}".encode())
        return
    try:
        answer = OPERATIONS[operation](**request)
    except Problem as problem:
        answer = {"problem": problem.kind, "text": str(problem)}
    except Exception:
        answer = {"problem": "bug", "text": traceback.format_exc()}
    text = json.dumps(answer)
    print(hashlib.sha256(text.encode()).hexdigest(), text, end="")
