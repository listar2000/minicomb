"""The versions of an item's files, one in each line, like a short log of Git."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from rich.text import Text

from minicomb.cli.text import ENDLESS, clean, cut, in_columns, inner_step, listed, many, who
from minicomb.engine.parts import ItemVersion

_SHORT = 7
"""How much of an ID is shown, as in Git, unless two versions begin with the same."""


def short_ids(versions: Sequence[ItemVersion]) -> dict[str, str]:
    """The beginning of each ID that no other version of the item has."""
    ids = {version.id for version in versions}
    size = next(size for size in range(_SHORT, 33) if len({id[:size] for id in ids}) == len(ids))
    return {id: id[:size] for id in ids}


def version_line(version: ItemVersion) -> str:
    """One that was just made."""
    line = Text("   ").join([Text(version.id[:_SHORT]), _made_by(version), files_in_short(version.files)])
    return cut(line, ENDLESS).plain


def version_lines(versions: Sequence[ItemVersion], width: int) -> list[Text]:
    """A table with a row for each version: what made it, and what it added, changed and deleted. One that does not
    follow the one above it says which one it follows. A column that would say nothing is left out."""
    if not versions:
        return []
    short = short_ids(versions)
    names = ["  version", "follows", "step", "made by", "files"]
    rows = [
        [
            Text(f"  {short[version.id]}", "bold"),
            Text("" if version.parent == (last and last.id) else short.get(version.parent or "", ""), "dim"),
            Text(clean(inner_step(version.step))),
            _made_by(version),
            files_in_short(version.files),
        ]
        for last, version in zip([None, *versions], versions, strict=False)
    ]
    used = [n for n in range(len(names)) if n in (0, 3, 4) or any(row[n] for row in rows)]
    if len({row[2].plain for row in rows[1:]}) == 1 and 2 in used:
        used.remove(2)
    table: list[Sequence[Text] | Text] = [[row[n] for n in used] for row in rows]
    for n in range(len(versions) - 1, 0, -1):
        if versions[n].run != versions[n - 1].run:
            table.insert(n, Text("  started again", "dim"))
    return in_columns([Text(names[n], "dim") for n in used], *table, width=width)


def _made_by(version: ItemVersion) -> Text:
    match version.by:
        case "reply":
            part = version.part
            if part and part.attempt and part.agent == version.agent:  # Otherwise it is a judge.
                return Text(f"{who(version.agent, version.call)} {part.attempt}/{part.attempts}")
            return Text(clean(version.agent))
        case "landing":
            if not version.call:
                return Text("the result", "dim")
            name = version.agent or version.call.partition("#")[0].removesuffix(".work")
            return Text(f"{who(name, version.call)} lands")
        case "input":
            return Text("the input", "dim")
        case "command":
            return Text("a command", "dim")
        case "check":
            return Text("checks", "dim")
    return Text("its own code", "dim")


def files_in_short(files: Mapping[str, Mapping[str, Any]], most: int = 4) -> Text:
    """The first names of the files that were added, changed and deleted, each kind with a sign of its own."""
    added, deleted = files["added"], files["deleted"]
    others = {*added["first"], *deleted["first"]}
    changed = {
        "count": files["changed"]["count"] - added["count"] - deleted["count"],
        "first": [name for name in files["changed"]["first"] if name not in others],
    }
    kinds = (("+", added, "green"), ("~", changed, "yellow"), ("-", deleted, "red"))
    told = [Text(f"{sign} {_names(kind, most)}", style) for sign, kind, style in kinds if kind["count"]]
    return Text("  ").join(told)


def _names(kind: Mapping[str, Any], most: int) -> str:
    """Of very many files, the event may have no name of this kind."""
    return listed(kind, most) if kind["first"] else many(kind["count"], "file")
