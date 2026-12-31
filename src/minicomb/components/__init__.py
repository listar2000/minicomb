"""Fill in prompts and put together task files. Copy a function into your pipeline if you need to change it."""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import tomllib
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath
from string import Template

from minicomb import FileProblem, Workspace

__all__ = ["name_task", "pack", "prompts"]


def prompts(folder: Path) -> Callable[..., str]:
    """Return a prompt reader that a step can take as an argument.

    With `prompt = prompts(folder)`, `prompt("requests", count=10)` reads `folder/requests.md` and fills in `$count`.
    Pass a mapping as the second argument to share values across prompts, using keywords to override them.
    As in `string.Template`, write `$$` for a dollar sign. Braces in JSON and dollars in the values stay as they are.
    A missing file raises `FileNotFoundError`. A stray `$`, a missing value or an unused keyword raises `ValueError`.

    When a step takes the reader as an argument, only the folder's path counts when the run resumes.
    Pass the filled text to the step if editing the prompt should make the step run again.
    """

    def ask(name: str, shared: Mapping[str, object] | None = None, /, **values: object) -> str:
        file = folder / f"{name}.md"
        text, used = _fill(file, file.read_text(), {**(shared or {}), **values})
        _check_unused(str(file), values.keys() - used)
        return text

    return ask


def _fill(file: Path, text: str, values: Mapping[str, object]) -> tuple[str, set[str]]:
    template = Template(text)
    if not template.is_valid():
        raise ValueError(f"{file}: stray $. Write $name for a placeholder or $$ for a dollar sign")
    names = set(template.get_identifiers())
    if missing := names - values.keys():
        raise ValueError(f"{file}: missing values for {', '.join(sorted(missing))}. Write $$ for a dollar sign")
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
    Write `$${API_KEY}` to leave `${API_KEY}` for Harbor. Passing a key in `fill` writes it into the task.
    A stray `$`, a missing value, a value used in neither file or invalid TOML raises `ValueError`.

    Each key of `files` names a place in the task. Copy its file or folder unchanged from the workspace (a string)
    or this computer (a `Path`), without filling in placeholders. A missing source raises `FileProblem`.

    Give the task a subfolder of its own. If `task` is the workspace itself or overlaps a source in the
    workspace, raise `ValueError` before changing anything. Links are not followed for this, so give no source that
    leads into `task` through a link: it is gone when it would be copied.
    """
    task = posixpath.normpath(task)
    if task == ".":
        raise ValueError('pack would replace the whole workspace. Give the task a subfolder such as "task"')
    files = files or {}
    for source in files.values():
        if isinstance(source, str):
            path = PurePosixPath(posixpath.normpath(source))
            if path.is_relative_to(task) or PurePosixPath(task).is_relative_to(path):
                raise ValueError(f"{source!r} and {task!r} overlap. Give the task a folder of its own")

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
        escaped = {
            name: json.dumps(str(value), ensure_ascii=False)[1:-1].replace("\x7f", r"\u007f")
            for name, value in values.items()
        }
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


async def name_task(ws: Workspace, title: str, *, task: str = "task") -> str:
    """Return a folder name for the finished task in `task`.

    Start with `"task"` and the words of the lowercased title (ASCII letters and digits), joined by hyphens.
    Keep the first 50 characters and drop any trailing hyphen. To tell tasks with the same title apart,
    append a hyphen and the first eight hex digits of a hash of the file names and contents in `task`.
    Raise `FileProblem` if the folder is missing or empty.
    """
    hashes = await ws.at(task).hashes()
    if not hashes:
        raise FileProblem(f"{task} is missing or empty")
    words = re.findall(r"[a-z0-9]+", title.lower())
    prefix = "-".join(["task", *words])[:50].rstrip("-")
    files = json.dumps(hashes, sort_keys=True)
    return f"{prefix}-{hashlib.sha256(files.encode()).hexdigest()[:8]}"
