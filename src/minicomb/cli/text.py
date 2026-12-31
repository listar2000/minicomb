"""How the command line writes things: numbers, texts by others, columns and commands. Every page uses these, so that
the same thing looks the same everywhere."""

from __future__ import annotations

import json
import re
import shlex
import unicodedata
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.text import Text

from minicomb.engine.record.events import ItemState, Spent, Status
from minicomb.engine.record.shortfall import Shortfall
from minicomb.settings import SOURCE

REPOSITORY = f"https://github.com/listar2000/minicomb/blob/{SOURCE}"
"""The files as they were in this version."""

MARKS: dict[Status, tuple[str, str]] = {
    "done": ("✓", "green"),
    "rejected": ("✗", "yellow"),
    "failed": ("!", "red"),
    "running": ("▸", "cyan"),
    "waiting": ("·", "dim"),
    "paused": ("‖", "blue"),
}
"""The mark and the colour of each status. Its name is always there too, so nobody has to see the colour."""

ENDLESS = 100_000
"""The width of what is not a terminal. A program that reads the output wants each line whole."""
READABLE = 100
"""The widest that a page gets where that is up to us, also in a wider terminal."""
_PROSE = 76
"""The same for what someone wrote in whole sentences."""
_LONGEST = 300
"""How much of a text a page shows on one line, where another page has all of it."""

_A_FEW_WORDS = 50
"""How much a page of many items says about one of them."""

_LAYOUT = Console(width=ENDLESS)
"""Only for `Text.wrap`, which wants one."""


def many(count: int, thing: str) -> str:
    return f"{count} {thing}{'' if count == 1 else 's'}"


def inner_step(step: str) -> str:
    """A step without the pipeline's own, which is around all of them."""
    outer, _, inner = step.partition("/")
    return inner or outer


def duration(seconds: float) -> str:
    minutes, seconds = divmod(max(int(seconds), 0), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def listed(names: Mapping[str, Any], most: int = 5) -> str:
    """The names of files in an event `committed`, or the first of them and how many more there are."""
    first = names["first"][:most]
    more = names["count"] - len(first)
    return ", ".join(map(clean, first)) + (f" and {more} more" if more else "")


def cost(spent: Spent) -> str:
    """What something cost, with a plus when it may be more because nobody knows the cost of a part, and with `≈` when
    a part of it comes from public prices. Less than ten cents get a third digit, because items that cost little should
    not all look the same."""
    usd = spent.cost_usd
    if spent.some_cost_unknown and not usd:
        return "$ ?"
    about = "≈" if spent.some_cost_estimated else ""
    if 0 < usd < 0.0005 and not spent.some_cost_unknown:
        return f"{about}<$0.001"
    digits = 3 if 0.0005 <= usd < 0.0995 else 2
    return f"{about}${usd:,.{digits}f}{'+' if spent.some_cost_unknown else ''}"


def about_plus(spent: Spent, without_price: Sequence[str], width: int) -> list[Text]:
    """What the plus of a `cost` stands for, if it has one."""
    if not cost(spent).endswith("+"):
        return []
    models = listed({"first": without_price, "count": len(without_price)})
    why = f"no cost is known for {models}" if models else "the cost of a part was not reported"
    return [Text(line, "dim") for line in paragraphs(f"The + means that more may have been spent: {why}.", width)]


def costs(column: Iterable[Spent]) -> list[str]:
    """The cells of a column, with the decimal points below each other. What spent nothing is empty."""
    told = [cost(each) if each.tokens or each.cost_usd or each.some_cost_unknown else "" for each in column]
    tails = [len(text.partition(".")[2]) for text in told]
    longest = max(tails, default=0)
    return [text + " " * (longest - tail) for text, tail in zip(told, tails, strict=True)]


def clean(text: str) -> str:
    """`text` as one line that cannot change the terminal, for whatever an agent or a tool may have written.

    It leaves out control characters, and invisible ones that turn the text around or join characters into one. So
    each character is as wide as rich expects.
    """
    text = " ".join(re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text).split())
    return "".join(c for c in text if unicodedata.category(c)[0] != "C" and c not in "\ufe0e\ufe0f")


def as_json(value: Any, *, indent: int | None = None) -> str:
    """A value as JSON. An agent may have written the text in it, so nothing in it can change the terminal."""
    text = json.dumps(value, ensure_ascii=False, indent=indent, default=str)
    return "".join(c if c.isprintable() or c == "\n" else json.dumps(c)[1:-1] for c in text)


# A value from another command, such as `$(ls | wc -l)`, is a part of what the agent does. `${A:-a b}` may hold spaces.
_WORD = r"""(?: "(?:[^"`$\\]|\\.|\$(?![({]))*" | '[^']*' | [^\s"'`$;&|()\\] | \\. | \$(?![({]) )"""
_SETTING_UP = re.compile(
    rf"""^(→\ \S+:\ )
    (?: (?: cd\ {_WORD}+ | set\ -\w+(?:\ pipefail)? | (?:export\ )?[A-Za-z_]\w*={_WORD}* )(?:\ ?(?:&&|;))?\  )+ """,
    re.VERBOSE,
)
_JSON = re.compile(r"""\s*(?: ```json | \{\s*["}] | \[\s*["{\]] | "[^"]*":\s | [\s{}\[\]",]*$ )""", re.VERBOSE)
_KEYS = re.compile(r'"\w+":\s.*"\w+":\s')

WRITING = "writing its answer"
"""Shown in place of a part of an answer in JSON, such as a judge's. It is for minicomb, and a part of it says
nothing."""


def last_said(text: str) -> str:
    """The last line of what an agent wrote and used, for a page that has room for only one."""
    lines = [line for line in map(clean, text.splitlines()) if line]
    if lines and not lines[-1].startswith("→ "):
        cut_off = len(lines[-1]) > 500 and _KEYS.search(lines[-1])  # Of a long answer, only the end may be there.
        if cut_off or is_json(lines[-1]):
            return WRITING
    return without_setting_up(next((line for line in reversed(lines) if any(map(str.isalnum, line))), ""))


def is_json(text: str) -> bool:
    """Whether it is JSON, or begins with a line of it."""
    return bool(_JSON.match(text))


def without_setting_up(tool: str) -> str:
    """A tool that an agent used, without how its command gets into its folder, because that is not what it does
    there."""
    return _SETTING_UP.sub(r"\1", tool)


# Problems


def those_that_stop(problems: Sequence[str]) -> list[str]:
    """Without the criteria that have what they need."""
    return [problem for problem in problems if not ((short := Shortfall.read(problem)) and short.enough)]


def points_of(result: Mapping[str, Any]) -> str:
    """How many points a rubric that did not pass gave and needs, in its own words. For another check, nothing."""
    points = re.match(
        r".* gives \d+ of \d+ points\. It needs .*?\.(?= What is good already:$|$)", result.get("note", ""), re.M
    )
    return clean(points[0]) if points else ""


def reason_of(item: ItemState) -> str:
    """Why an item ended, without the problem that a loop repeats at the end of its reason."""
    reason = item.reason or ""
    for problem in item.problems[:1]:
        if reason != problem:
            reason = reason.removesuffix(problem).rstrip().removesuffix(":")
    return reason


def in_short(item: ItemState) -> str:
    """What the last checks of an item found, by the names of the criteria and the checks. A problem that no check found
    stands for itself."""
    found = [(result["name"], problem) for result in item.checks for problem in result["problems"]]
    if [problem for _, problem in found] != [*item.problems]:
        found = [(problem, problem) for problem in item.problems]
    told = [(name, Shortfall.read(problem)) for name, problem in found]
    names = [short.criterion if short else name for name, short in told if not (short and short.enough)]
    return clean(", ".join(dict.fromkeys(names)))


def stopped_by(item: ItemState) -> str:
    """Why an item was rejected or failed, in a few words. Its own page has all of them."""
    return cut(in_short(item) or clean(item.reason or ""), _A_FEW_WORDS).plain


# Lines and columns


def cut(text: Text | str, width: int, style: str = "") -> Text:
    """One line of at most `width`, which ends in an ellipsis when something is missing."""
    line = Text(text, style) if isinstance(text, str) else text.copy()
    line.truncate(max(min(width, _LONGEST), 1), overflow="ellipsis")
    return line


def first_lines(text: str, width: int, count: int) -> list[str]:
    """The start of `text`, in at most `count` lines. The last one ends in an ellipsis when something is missing."""
    lines = wrap(text[: count * _LONGEST], width)
    if len(lines) > count or len(text) > count * _LONGEST:
        last = min(len(lines), count) - 1  # A character may take no room, so a long text can have few lines.
        lines = [*lines[:last], cut(f"{lines[last]}…", width).plain]
    return lines


def wrap(text: str, width: int) -> list[str]:
    """`text` in lines of at most `width`. There is always one, even if it is empty."""
    return [line.plain.rstrip() for line in Text(text).wrap(_LAYOUT, max(width, 1))] or [""]


def paragraphs(text: str, width: int) -> list[str]:
    """What someone wrote, wrapped, with its own lines. In a pipe, each of them stays whole."""
    width = width if width > READABLE * 100 else min(width, _PROSE)
    return [line for each in text.strip().splitlines() for line in wrap(clean(each), width)]


def whole(text: str) -> Text:
    """A cell that is not wrapped, for what someone may copy."""
    return Text(text, no_wrap=True, overflow="ignore")


def pad(text: Text | str, width: int, *, right: bool = False) -> Text:
    """`text` with spaces up to `width`, before it if it belongs to the `right`. A longer one stays whole."""
    text = Text(text) if isinstance(text, str) else text.copy()
    space = " " * (width - text.cell_len)
    return Text(space).append_text(text) if right else text.append(space)


def flow(parts: Sequence[Text], width: int) -> list[Text]:
    """Put parts on one line, and on the next when they do not fit."""
    lines: list[Text] = []
    for part in parts:
        if lines and lines[-1].cell_len + 3 + part.cell_len <= width:
            lines[-1].append("   ").append_text(part)
        else:
            lines.append(Text.assemble(part))  # A copy would give its style to what is added to it.
    return lines


def in_columns(
    *rows: Sequence[str | Text] | Text,
    width: int,
    names: Sequence[str] = (),
    right: Collection[int] = (),
    indent: int = 0,
) -> list[Text]:
    """Rows of cells that line up, below the `names` of the columns, and a line of its own for a row that is one text.
    The columns in `right` line up there, and one without anything in it is left out.

    The last cell of a row is wrapped beside the others, or below them when they leave it too little room.
    """
    table = [row if isinstance(row, Text) else [*map(_cell, row)] for row in rows]
    in_cells = [row for row in table if not isinstance(row, Text)]
    used = [n for n, column in enumerate(zip(*in_cells, strict=True)) if any(cell.plain.strip() for cell in column)]
    if names:
        table.insert(0, header := [Text(name, "dim") for name in names])
        in_cells.append(header)
    widths = [max(row[n].cell_len for row in in_cells) for n in used]
    start = indent + sum(widths[:-1]) + 3 * len(widths[:-1])
    below = bool(widths) and width - start < min(widths[-1], 24)
    start = indent + 4 if below else start

    lines = []
    for row in table:
        if isinstance(row, Text):
            lines.append(row)
            continue
        cells = [pad(row[n], size, right=n in right) for n, size in zip(used, widths, strict=True)]
        line = Text(" " * indent) + Text("   ").join([*cells[:-1], Text()])
        last = cells[-1] if cells else Text()
        last.rstrip()  # Otherwise a short cell would be cut in the space behind it.
        if below and last:
            lines.append(line)
            line = Text(" " * start)
        first, *others = last.wrap(_LAYOUT, max(width - start, 1)) or [Text()]
        lines += [line + first, *(Text(" " * start) + other for other in others)]
    for line in lines:
        line.rstrip()
    return lines


def _cell(cell: str | Text) -> Text:
    return Text(cell) if isinstance(cell, str) else cell


# What someone may type


def typed(text: str) -> Text:
    """Colour what is typed as it stands. The rest stands for something else."""
    colored = Text(text)
    colored.highlight_regex(r"\bminicomb [a-z]+|--[a-z-]+", "bold cyan")
    return colored


_SHELL_WORD = re.compile(r"""(?:[^\s'"\\]|\\.|'[^']*'|"(?:[^"\\]|\\.)*")+""")


def in_shell_lines(command: str, width: int) -> list[str]:
    if Text(command).cell_len <= width:
        return [command]
    parts: list[str] = []
    for word in _SHELL_WORD.findall(command):
        belongs = parts and (word == "&&" or (parts[-1].startswith("--") and " " not in parts[-1] and word[0] != "-"))
        parts[-1:] = [f"{parts[-1]} {word}"] if belongs else [*parts[-1:], word]
    lines = parts[:1]
    for part in parts[1:]:
        fits = Text(f"{lines[-1]} {part}").cell_len <= width - 2 and not lines[-1].endswith("&&")
        lines[-1:] = [f"{lines[-1]} {part}"] if fits else [f"{lines[-1]} \\", f"  {part}"]
    return lines


def path_here(path: Path) -> str:
    """A path as one would type it here."""
    path = path.absolute()
    return shlex.quote(str(path.relative_to(Path.cwd()) if path.is_relative_to(Path.cwd()) else path))
