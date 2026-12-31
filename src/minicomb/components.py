"""Prompts and Harbor tasks. Copy a function into your pipeline if you need to change it."""

from __future__ import annotations

import json
import posixpath
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from string import Template

from minicomb import Check, Workspace
from minicomb.harbor import noop_fails, oracle_passes, solution_fails, valid

__all__ = ["pack", "prompts", "proven"]


def prompts(folder: Path) -> _Prompts:
    """Return a prompt reader that a step can take as an argument.

    With `ask = prompts(folder)`, `ask("requests", count=10)` reads `folder/requests.md` and fills in `$count`.
    As in `string.Template`, write `$$` for a dollar sign. Braces in JSON and dollars in the values stay as they are.
    A missing file raises `FileNotFoundError`. A stray `$`, a missing value or an unused one raises `ValueError`.
    """
    return _Prompts(folder)


@dataclass(frozen=True)
class _Prompts:
    folder: Path

    def __call__(self, name: str, /, **values: object) -> str:
        file = self.folder / f"{name}.md"
        text, used = _fill(file, file.read_text(), values)
        _check_unused(str(file), values.keys() - used)
        return text


def _fill(file: Path, text: str, values: Mapping[str, object]) -> tuple[str, set[str]]:
    template = Template(text)
    if not template.is_valid():
        raise ValueError(f"{file}: stray $. Write $name for a placeholder or $$ for a dollar sign")
    names = set(template.get_identifiers())
    if missing := names - values.keys():
        raise ValueError(f"{file}: missing values for {', '.join(sorted(missing))}")
    return template.substitute(values), names


def _check_unused(where: str, unused: set[str]) -> None:
    if unused:
        raise ValueError(f"{where}: no placeholder for {', '.join(sorted(unused))}")


async def pack(
    ws: Workspace,
    template: Path,
    task: str,
    *,
    fill: Mapping[str, object] | None = None,
    files: Mapping[str, str | Path] | None = None,
) -> None:
    """Replace `task` in the workspace with the folder `template` on this computer.

    Fill `$name` from `fill` in the template's `instruction.md` and `task.toml`. Either file may be absent.
    In `task.toml`, put each placeholder inside double quotes, as in `name = "tasks/$name"`.
    A stray `$`, a missing value, a value used in neither file or invalid TOML raises `ValueError`.

    Each key of `files` names a place in the task. Copy its file or folder unchanged from the workspace (a string)
    or this computer (a `Path`), without filling in placeholders. A missing source raises `FileProblem`.

    Raise `ValueError` before changing anything if `task` is the workspace itself or a source in `files` is
    `task` or inside it. Keep those sources outside the task so you can pack it again.
    """
    task = posixpath.normpath(task)
    if task == ".":
        raise ValueError('pack would replace the whole workspace. Give the task a subfolder such as "task"')
    files = files or {}
    for source in files.values():
        if isinstance(source, str) and PurePosixPath(posixpath.normpath(source)).is_relative_to(task):
            raise ValueError(f"pack would remove {source!r}. Keep it outside the task folder {task!r}")

    out = ws.at(task)
    await ws.copy(template, task)
    values = fill or {}
    unused = set(values)
    if await out.exists("instruction.md"):
        text, used = _fill(template / "instruction.md", await out.read("instruction.md"), values)
        unused -= used
        await out.write("instruction.md", text)
    if await out.exists("task.toml"):
        file = template / "task.toml"
        # TOML's double-quoted strings understand the escapes that JSON writes.
        escaped = {name: json.dumps(str(value), ensure_ascii=False)[1:-1] for name, value in values.items()}
        text, used = _fill(file, await out.read("task.toml"), escaped)
        unused -= used
        try:
            tomllib.loads(text)
        except tomllib.TOMLDecodeError as error:
            raise ValueError(f"{file}: {error}") from error
        await out.write("task.toml", text)
    _check_unused(f"{template}/instruction.md and {template}/task.toml", unused)

    for name, source in files.items():
        await out.copy(source, name, of=ws if isinstance(source, str) else None)


def proven(task: str = ".", *, wrong: str | Sequence[str] = ()) -> list[Check | tuple[Check, ...]]:
    """Check that the Harbor task in `task` is valid, then try the solutions at the same time.

    The task's solution has to pass. Doing nothing and each solution in `wrong` have to fail. Give one name or
    several, each a script or a solution folder relative to the workspace. Missing files raise no error here.
    The checks report problems when you pass the list to `verify` or `until`.
    """
    names = (wrong,) if isinstance(wrong, str) else wrong
    return [
        valid.at(task),
        (oracle_passes.at(task), noop_fails.at(task), *(solution_fails(name, task=task) for name in names)),
    ]
