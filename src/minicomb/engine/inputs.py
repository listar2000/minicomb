"""Reads what the items of a run start from, out of an input file or a command, and finds every mistake in it."""

from __future__ import annotations

import json
import os
import posixpath
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, fields, replace
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal

from minicomb.errors import SettingsError, closest, instead, misspelling_of, nearest

_ALIKE = "all items of a run need the same"

type _Kind = Literal["file", "folder"]
_KINDS = ("file", "folder")
STARTED_AT = "started_at"
"""The field in which the input file of a run says when that was started. A new run from it takes no notice of that."""
_LONGEST = 255
"""So long can the name of a folder be, on Linux and on a Mac."""


@dataclass(frozen=True)
class Entry:
    """What one item starts from. It has a file or a folder, never both, and maybe neither."""

    prompt: str | None = None
    file: Path | None = None
    folder: Path | None = None
    output: str | None = None
    """The name of its folder in an export, if the input file has one."""

    @property
    def path(self) -> Path | None:
        return self.file or self.folder

    @property
    def kind(self) -> _Kind | None:
        return "file" if self.file else "folder" if self.folder else None

    def in_short(self) -> str:
        """The name of its file or folder and the beginning of its prompt, to tell it from others on a page."""
        name = f"{self.path.name}{'/' if self.folder else ''}" if self.path else ""
        prompt = " ".join((self.prompt or "").split())
        return ", ".join(filter(None, (name, f"{prompt[:99]}…" if len(prompt) > 100 else prompt)))

    def as_json(self) -> dict[str, str]:
        """Its fields as in an input file, without those that it does not have."""
        given = {each.name: getattr(self, each.name) for each in fields(self)}
        return {name: str(value) for name, value in given.items() if value is not None}

    @classmethod
    def of(cls, fields: Mapping[str, str]) -> Entry:
        """The one with these fields, as an input file has them."""
        given: dict[str, Any] = {name: Path(text) if name in _KINDS else text for name, text in fields.items()}
        return cls(**given)


@dataclass(frozen=True)
class Needs:
    """What a pipeline needs of each item."""

    pipeline: str
    """Its name, for the errors."""
    prompt: Literal["needed", "optional", "refused"]
    path: str | None = None
    """Where in the workspace the file or folder goes. A folder is needed if this ends with a slash, and a file
    otherwise. With None, an item may have either or neither, and it goes into `input/`."""

    def unmet(self, entry: Entry, found: _Kind | None = None) -> Iterator[str]:
        """What `entry` does not have. `found` is what is at its path, if somebody looked."""
        if self.prompt == "needed" and entry.prompt is None:
            yield f"{self.pipeline} needs a prompt"
        if self.prompt == "refused" and entry.prompt is not None:
            yield f'{self.pipeline} takes no prompt; add the argument "prompt" to it'
        wanted = self.path and ("folder" if self.path.endswith("/") else "file")
        if wanted and (found or entry.kind) != wanted:
            but = f", and {entry.path} is a {found}" if found else ""
            yield f"{self.pipeline} needs a {wanted}, for {self.path}{but}"

    def place(self, entry: Entry) -> str:
        """Where in the workspace the file or folder of `entry` goes."""
        if self.path:
            return posixpath.normpath(self.path)
        return f"input/{entry.file.name}" if entry.file else "input"


def read_entries(prompts: Sequence[str], paths: Sequence[str], file: Path | None, needs: Needs) -> list[Entry]:
    """The items that a command asks for: those of the input file `file`, or those that `prompts` and `paths` make. All
    paths in them are absolute.

    Raise `SettingsError` with a line for each mistake. If the items are not all alike, it names only the first that
    differs.
    """
    if file and (prompts or paths):
        raise SettingsError(f"{file} has all items of the run; leave out -i, or the prompts and paths beside it")
    entries, problems = _in_file(file) if file else _typed(prompts, paths)
    folder = file.parent if file else Path()
    problems += _problems(entries, folder, needs, file)
    if problems:
        raise SettingsError("\n".join(dict.fromkeys(problems)))  # What was typed has no numbers, so lines repeat.

    def absolute(path: Path | None) -> Path | None:
        return path and (folder / path).absolute()  # A step may change the current folder later.

    return [replace(each, file=absolute(each.file), folder=absolute(each.folder)) for each in entries.values()]


def input_file(entries: Iterable[Entry]) -> dict[str, Any]:
    """The input file that has these entries, as JSON."""
    return {"items": [entry.as_json() for entry in entries]}


@dataclass(frozen=True)
class _Repeats:
    """An object in an input file that has a field more than once. JSON would keep only the last."""

    field: str


def _object(pairs: Sequence[tuple[str, Any]]) -> dict[str, Any] | _Repeats:
    names = [name for name, _ in pairs]
    repeated = next((name for name in names if names.count(name) > 1), None)
    return dict(pairs) if repeated is None else _Repeats(repeated)


def _typed(prompts: Sequence[str], paths: Sequence[str]) -> tuple[dict[int, Entry], list[str]]:
    """The entries by their numbers, with the paths as they were typed, and a problem for each path that has none."""
    if not paths:
        return dict(enumerate(map(Entry, prompts or [None]), 1)), []
    if prompts and not len(prompts) == len(paths) == 1:
        raise SettingsError(
            f"{_many(len(prompts), 'prompt')} and {_many(len(paths), 'path')}: it is not clear which belong together; "
            "write an input file"
        )
    entries, problems = {}, []
    for number, path in enumerate(paths, 1):
        if kind := _kind_of(path):
            entries[number] = replace(Entry.of({kind: path}), prompt=prompts[0] if prompts else None)
        else:  # An empty one would be the current folder.
            problems.append(_missing(Path(path), "file or folder") if path else "one of the paths is empty")
    return entries, problems


def _in_file(file: Path) -> tuple[dict[int, Entry], list[str]]:
    """The entries by their numbers, with the paths as they are written, and what is wrong with the fields of others."""
    entries, problems = {}, []
    for number, item in enumerate(_items_in(file), 1):
        if wrong := [*_wrong_fields(item)]:
            problems += [f"{file}, item {number}: {problem}" for problem in wrong]
        else:
            entries[number] = Entry.of(item)
    return entries, problems


def _items_in(file: Path) -> list[Any]:
    try:
        content = json.loads(file.read_bytes(), object_pairs_hook=_object)
    except FileNotFoundError:
        raise SettingsError(f"{file}: there is no such file{nearest(file, file.parent.glob('*.json'))}") from None
    except OSError as error:
        raise SettingsError(f"{file}: {error.strerror}") from error
    except ValueError as error:  # Not JSON, or not even text.
        raise SettingsError(f"{file}: this is not valid JSON: {error}") from error
    if isinstance(content, _Repeats):
        raise SettingsError(f'{file} has "{content.field}" more than once')
    others = [name for name in content if name not in ("items", STARTED_AT)] if isinstance(content, dict) else []
    if not isinstance(content, dict) or "items" not in content:
        if slip := next((name for name in others if misspelling_of(name, ["items"])), None):
            raise SettingsError(f'{file}: there is no field "{slip}"; did you mean "items"?')
        raise SettingsError(f'{file} has no "items"; to give it as an input, leave out -i')
    if others:
        raise SettingsError(f'{file}: there is no field "{others[0]}" beside "items"')
    items = content["items"]
    if not isinstance(items, list) or not items:
        raise SettingsError(f'{file}: "items" has to be a list with at least one entry')
    return items


def _wrong_fields(item: object) -> Iterator[str]:
    if isinstance(item, _Repeats):
        yield f'it has "{item.field}" more than once'
        return
    if not isinstance(item, dict):
        yield 'it has to be an object, such as {"prompt": "a cat image"}'
        return
    known = [each.name for each in fields(Entry)]
    for name, value in item.items():
        if name not in known:
            yield f'there is no field "{name}"; {instead(name, known)}'
        elif not isinstance(value, str):
            yield f'"{name}" has to be a string'
        elif not value and name in _KINDS:  # It would be the folder of the input file.
            yield f'"{name}" is empty'
        elif "\0" in value:
            yield f'"{name}" has a NUL character in it'
        elif name == "file" and value.endswith(("/", "/.")):  # `Path` would forget that.
            yield '"file" ends with a slash, as only a folder can'
        elif name == "output" and len(value.encode(errors="replace")) > _LONGEST:
            yield f'"output" is longer than {_LONGEST} bytes, so no folder can have that name'


def _problems(entries: Mapping[int, Entry], folder: Path, needs: Needs, file: Path | None) -> Iterator[str]:
    """What is wrong with entries whose paths start at `folder`. `file` is the input file, if they are from one."""
    shapes: dict[int, list[str]] = {}
    """What each entry has, without those that the pipeline cannot take: for them, that is the better error."""
    for number, entry in entries.items():
        at = f"{file}, item {number}: " if file else ""
        if entry.output is not None and not is_name(entry.output):
            yield f'{at}"{entry.output}" is not a name; an output is one folder'
        if entry.file and entry.folder:
            yield f"{at}it has a file and a folder; put the file in the folder"
            continue
        found = _kind_of(folder / entry.path) if entry.path else None
        if entry.path and entry.kind and not found:
            yield at + _missing(entry.path, entry.kind, folder)
        if unmet := [*needs.unmet(entry, found)]:
            yield from (at + problem for problem in unmet)
            continue
        if found and found != entry.kind:
            yield f'{at}{entry.path} is a {found}; write "{found}" instead of "{entry.kind}"'
        parts = ("prompt" if entry.prompt is not None else None, found or entry.kind)
        shapes[number] = [f"a {part}" for part in parts if part]
    yield from _different(entries, shapes, file)
    yield from _same_outputs(entries, file)


def _different(entries: Mapping[int, Entry], shapes: Mapping[int, list[str]], file: Path | None) -> Iterator[str]:
    """The first entry that has something else than those before it. An odd one at the start would name all others."""
    for (_, others), (number, has) in pairwise(shapes.items()):
        if has != others:
            if file:
                has, others = (" and ".join(each) or "no input" for each in (has, others))
                yield f"{file}, item {number}: it has {has}, and item {min(shapes)} has {others}; {_ALIKE}"
            else:  # Only the paths can differ, because a prompt was typed for none or for the only one.
                path, other = entries[number].path, entries[min(shapes)].path
                yield f"{path} is {has[-1]}, and {other} is {others[-1]}; {_ALIKE}"
            return


def is_name(output: str) -> bool:
    """Whether an output can have this name: one folder, and not a way to another."""
    return output not in ("", "..") and Path(output).name == output


def _same_outputs(entries: Mapping[int, Entry], file: Path | None) -> Iterator[str]:
    seen: dict[str, int] = {}
    for number, output in ((number, entry.output) for number, entry in entries.items() if entry.output):
        first = seen.setdefault(output.casefold(), number)
        if first != number:
            other = entries[first].output
            both = f'both have the output "{output}"'
            if other != output:
                both = f'have the outputs "{other}" and "{output}", which are the same folder on a Mac'
            yield f"{file}: items {first} and {number} {both}"


def _kind_of(path: str | Path) -> _Kind | None:
    # Unlike those of `Path`, these raise no error for a folder that is closed or a name that is too long.
    return "folder" if os.path.isdir(path) else "file" if os.path.isfile(path) else None


def _missing(path: Path, kind: str, folder: Path = Path()) -> str:
    beside = (folder / path).parent.glob("*")
    meant = closest(path.name, [other.name for other in beside if kind in (_kind_of(other), "file or folder")])
    return f"there is no {kind} {path}" + (f"; did you mean {path.with_name(meant)}?" if meant else "")


def _many(count: int, thing: str) -> str:
    return f"{count} {thing}{'' if count == 1 else 's'}"
