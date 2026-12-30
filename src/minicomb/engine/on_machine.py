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

The commands of a turn run in a box, a container that `crun` makes. When the turn ends, the box ends with everything in
it. Nothing here looks for processes.
"""

from __future__ import annotations

import base64
import bisect
import contextlib
import fcntl
import functools
import hashlib
import heapq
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
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from typing import Any, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from patterns import covers  # ty: ignore[import-not-found]

TOP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
"""`/mc`. This file is in `helper/` there."""
COMMITS, VIEWS, RUN, STAGE, TRASH = (f"{TOP}/{name}" for name in ("commits", "views", "run", "stage", "trash"))
SAFE, FIRST, SETTINGS = (f"{TOP}/{name}.json" for name in ("safe", "first", "settings"))
CRUN = ["/usr/local/lib/minicomb/crun", "--cgroup-manager=cgroupfs", f"--root={RUN}/crun"]

MOST_LAYERS = 16
"""More would make every look at a file slower, and Linux takes only so many."""
MOST_LINKS = 60_000
"""How many names one file may have. The limit of ext4 is 65,000."""
MANY = 2000
"""More changed files than this are not in the answer, because the program asks for them only if it needs them."""
PIECE = 1 << 20
SECRET = b"[secret]"
OPAQUE = "trusted.overlay.opaque"
"""On a folder in a layer, it hides what older layers have in this folder."""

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
    ours = "10.77.0.0/16"
    _rule("nat", "POSTROUTING", "-s", ours, "!", "-d", ours, "-j", "MASQUERADE")
    _rule("filter", "FORWARD", "-s", ours, "-d", ours, "-j", "DROP")


def _try_box() -> None:
    """Start the box of an empty view and end it, so that a machine where that fails is refused at once."""
    view = uuid.uuid4().hex
    _make_view(view, {"folder": ".", "reading": {}, "memory_mb": 64, "layers": [_new_folder("no-files")]})
    _start(view, 1)
    close(view)


def _rule(table: str, chain: str, *rule: str) -> None:
    command = ["iptables", "-w", "-t", table]
    if subprocess.run([*command, "-C", chain, *rule], capture_output=True, check=False).returncode:
        _run([*command, "-A", chain, *rule])


def name_safe() -> dict[str, Any]:
    """Call this before each save. What it returns is what a machine made from the save will have."""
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
    for folder in folders:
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
    """The same as files in a folder in `/mc/stage`, to be downloaded. Whoever asks removes it with `discard`."""
    path = _new_folder(folder)
    for hash, (commit, name) in files.items():
        _lay([hash, 0, False, None], _place(commit, name), f"{path}/{hash}")
    return {}


def discard(folder: str) -> dict[str, Any]:
    _discard(f"{STAGE}/{folder}")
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
    """Open a view that `spec` describes: `at`, `sees`, `writes`, `evidence`, `folder`, `memory_mb`, and `reading`,
    which has a commit and a folder of it for each name."""
    with _locked(view):
        if not os.path.exists(f"{VIEWS}/{view}"):
            for commit, folder in ((spec["at"], spec["folder"]), *spec["reading"].values()):
                _check_folder(commit, folder)
            _make_view(view, {**spec, "layers": None})
    return {}


def _make_view(view: str, spec: Mapping[str, Any]) -> None:
    stage = _new_folder(view)
    for folder in ("workspace", "system", *(f"reading/{name}" for name in spec["reading"])):
        for part in ("up", "all", "shown"):
            os.makedirs(f"{stage}/{folder}/{part}")
    for hidden in filter(os.path.exists, HIDDEN):
        os.makedirs(os.path.dirname(f"{stage}/system/up{hidden}"), exist_ok=True)
        os.mknod(f"{stage}/system/up{hidden}", stat.S_IFCHR, 0)
    _new_network(view)
    _store(f"{stage}/view.json", {**spec, "over": 0, "answers": {}})
    os.rename(stage, f"{VIEWS}/{view}")


def move(view: str, to: str, box: int) -> dict[str, Any]:
    """Show another commit from the next command on."""
    with _locked(view):
        _end(view, box)
        _finish_commit(view)
        now = _load(f"{VIEWS}/{view}/view.json")
        _check_folder(to, now["folder"])
        _store(f"{VIEWS}/{view}/view.json", {**now, "at": to, "layers": None})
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
            _end(view, box)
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
    folder, top = f"{VIEWS}/{view}/workspace/up", "" if now["folder"] == "." else f"{now['folder']}/"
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
        "added": _names([name[len(top) :] for name in changed if name not in tree]),
        "deleted": _names([name[len(top) :] for name, entry in changed.items() if not entry]),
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
    _leave_only(f"{path}/workspace/up", decision["beside"])
    now = _load(f"{path}/view.json")
    _store(f"{path}/view.json", {**now, "at": answer["commit"], "layers": None, "answers": {id: answer}})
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


def _shown(files: Tree, spec: Mapping[str, Any]) -> set[str]:
    lists = {_patterns(some) for some in (spec["sees"], spec["writes"], *spec["evidence"])}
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
    now = _load(f"{VIEWS}/{view}/view.json")
    if now and box > now["over"]:
        _run([*CRUN, "delete", "--force", view])
        _store(f"{VIEWS}/{view}/view.json", {**now, "over": box})


def _is_running(view: str) -> bool:
    said = subprocess.run([*CRUN, "state", view], capture_output=True, check=False)
    return not said.returncode and json.loads(said.stdout)["status"] == "running"


def _start(view: str, box: int) -> None:
    """Start a box that shows the view, with what its turn has changed so far."""
    path = f"{VIEWS}/{view}"
    _run([*CRUN, "delete", "--force", view])  # The one before, or what is left of this one if it ended by itself.
    now = _load(f"{path}/view.json")
    layers = now["layers"] or _lower(view, now)
    _store(f"{path}/view.json", {**now, "over": box - 1, "layers": layers})
    shown = {"workspace": (layers, now["folder"])}
    for name, (commit, folder) in now["reading"].items():
        shown[f"reading/{name}"] = _paths(_layers(commit)), folder
    # The newer way to mount takes no list of layers that is longer than 255 characters.
    commands = [["export", "LIBMOUNT_FORCE_MOUNT2=always"], _overlay(f"{path}/system", ["/"])]
    for name, (layers, folder) in shown.items():
        os.makedirs(f"{path}/{name}/up/{folder}", exist_ok=True)
        commands += [_overlay(f"{path}/{name}", layers)]
        commands += [["mount", "--bind", f"{path}/{name}/all/{folder}", f"{path}/{name}/shown"]]
    commands += [[*CRUN, "run", "--detach", f"--bundle={path}", view]]
    with open(f"{path}/config.json", "w") as file:
        json.dump(_config(view, now, {f"/{name}": f"{path}/{name}/shown" for name in shown}), file)
    # The mounts are in a mount namespace that only the box has, so they end with it.
    _run(["unshare", "--mount", "bash", "-ec", "\n".join(map(shlex.join, commands))])


def _overlay(place: str, lower: Sequence[str]) -> list[str]:
    """How to mount `lower`, from the oldest to the newest layer, at `all` in this folder. What is changed goes to
    `up`."""
    shutil.rmtree(f"{place}/work", ignore_errors=True)
    os.mkdir(f"{place}/work")
    # No feature that would leave something else than files in the layer of a commit. Nothing has to be on the disk
    # before a save, so a program that waits for the disk need not.
    options = "redirect_dir=off,metacopy=off,index=off,volatile"
    options += f",lowerdir={':'.join(reversed(lower))},upperdir={place}/up,workdir={place}/work"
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
    }


def _lower(view: str, now: Mapping[str, Any]) -> list[str]:
    """The layers under what the view changes. If something is hidden, the last of them hides it, or if that is less
    work, one layer has just what is shown. What earlier turns left beside the commit gives way to its files."""
    path, layers = f"{VIEWS}/{view}/workspace", _layers(now["at"])
    tree, top = _tree(layers), "" if now["folder"] == "." else f"{now['folder']}/"
    files = {name[len(top) :]: entry for name, entry in tree.items() if name.startswith(top)}
    shown = _shown(files, now)
    folders = _folders_of(shown)
    _make_room(f"{path}/up/{top}", shown, folders)
    if len(shown) == len(files):
        return _paths(layers)
    _discard(f"{path}/hiding")
    _sweep()
    hiding = _tops(files.keys() - shown, folders)
    if len(shown) < len(hiding):
        places = _places(layers)
        only: Index = {top + name: files[name] for name in shown}
        _build(f"{path}/hiding", set(), only, {name: f"{places[name]}/{name}" for name in only})
        return [f"{path}/hiding"]
    for name in hiding:
        os.makedirs(os.path.dirname(f"{path}/hiding/{top}{name}"), exist_ok=True)
        os.mknod(f"{path}/hiding/{top}{name}", stat.S_IFCHR, 0)
    return [*_paths(layers), f"{path}/hiding"]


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
