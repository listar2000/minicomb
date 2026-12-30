"""How the command line writes things: numbers, texts by others, columns and commands. Every page uses these, so that
the same thing looks the same everywhere."""

from __future__ import annotations

import json
import re
import shlex
import time
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.text import Text

from minicomb.engine.events import ItemState, Spent, Status
from minicomb.engine.shortfall import Shortfall

MARKS: dict[Status, tuple[str, str]] = {
    "done": ("✓", "green"),
    "rejected": ("✗", "yellow"),
    "failed": ("!", "red"),
    "running": ("▸", "cyan"),
    "waiting": ("·", "dim"),
}
"""The mark and the colour of each status. Its name is always there too, so nobody has to see the colour."""

ENDLESS = 100_000
"""The width of what is not a terminal. A program that reads the output wants each line whole."""
READABLE = 100
"""The widest that a text of several lines gets, also in a wider terminal."""
_LONGEST = 300
"""How much of a text a page shows on one line, where another page has all of it."""

_LAYOUT = Console(width=ENDLESS)
"""Only for `Text.wrap`, which wants one."""


def many(count: int, thing: str) -> str:
    return f"{count} {thing}{'' if count == 1 else 's'}"


def listed(names: Mapping[str, Any], most: int = 5) -> str:
    """The names of files in an event `committed`, or the first of them and how many more there are."""
    first = names["first"][:most]
    more = names["count"] - len(first)
    return ", ".join(map(clean, first)) + (f" and {more} more" if more else "")


def who(agent: str, call: str | None) -> str:
    """An agent, with the number of its loop in a step that has several."""
    _, number, n = (call or "").partition("#")
    return f"{clean(agent)}{number}{n}"


def inner_step(step: str) -> str:
    """A step without the pipeline's own, which is around all of them."""
    outer, _, inner = step.partition("/")
    return inner or outer


def duration(seconds: float) -> str:
    minutes, seconds = divmod(max(int(seconds), 0), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def when(at: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(at))


def tokens(count: int) -> str:
    for size, unit in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "k")):
        if count >= size:
            return f"{count / size:.1f}{unit}"
    return str(count)


def cost(spent: Spent) -> str:
    """What something cost, with a plus when it may be more because nobody knows the cost of a part, and with `≈` when
    a part of it comes from public prices.

    It is short even when no cost is known, so that the columns stay where they are during a run. Less than ten cents
    get a third digit, because items that cost little should not all look the same.
    """
    usd = spent.cost_usd
    if spent.some_cost_unknown and not usd:
        return "$ ?"
    digits = 3 if 0.0005 <= usd < 0.0995 else 2
    return f"{'≈' if spent.some_cost_estimated else ''}${usd:,.{digits}f}{'+' if spent.some_cost_unknown else ''}"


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


def briefly(value: Any) -> str:
    """A value on one line. The fields of an object are easier to read without the signs that JSON needs."""
    if isinstance(value, dict) and value:
        return ", ".join(f"{clean(str(name))}: {as_json(each)}" for name, each in value.items())
    return as_json(value)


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


def name_of(problem: str) -> str:
    """What a problem is called in a list of several: its criterion, or if no rubric found it, its first line."""
    short = Shortfall.read(problem)
    first, _, more = problem.strip().partition("\n")
    return clean(_title(short) if short else f"{first} …" if more else first)


def finding(problem: str) -> tuple[str, str]:
    """The name of a problem, which is empty if no rubric found it, and what is wrong."""
    short = Shortfall.read(problem)
    return (clean(_title(short)), clean(short.why)) if short else ("", clean(problem))


def _title(short: Shortfall) -> str:
    """The points say something only where there are more than two answers."""
    return short.criterion if short.of == 1 else f"{short.criterion} {short.points}/{short.of}"


def those_that_stop(problems: Sequence[str]) -> list[str]:
    """Without the criteria that have what they need."""
    return [problem for problem in problems if not ((short := Shortfall.read(problem)) and short.enough)]


def needed_in_all(item: ItemState) -> str:
    """What a rubric says that the last checks asked, when each criterion has the points that it needs by itself, so
    that no problem says what is missing."""
    shorts = [Shortfall.read(problem) for problem in item.problems]
    if not shorts or any(short is None or short.needs for short in shorts):
        return ""
    notes = (points_of(result) for result in item.checks if set(result["problems"]) & set(item.problems))
    return next((note for note in notes if " in all" in note), "")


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


def in_short(problems: Sequence[str]) -> str:
    """All of them on one line, with their number first, because the end may be cut. One that is a sentence says
    enough by itself."""
    problems = those_that_stop(problems)
    if len(problems) == 1 and not Shortfall.read(problems[0]):
        return name_of(problems[0])
    return f"{many(len(problems), 'problem')}: {', '.join(map(name_of, problems))}"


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


def in_columns(*rows: Sequence[str | Text] | Text, width: int, right: Collection[int] = ()) -> list[Text]:
    """Rows of cells that line up, an empty line for a row without cells, and a line of its own for a row that is one
    text. The columns in `right` line up there.

    The last cell of a row is wrapped beside the others, or below them when they leave it too little room.
    """
    table = [
        row if isinstance(row, Text) else [Text(cell) if isinstance(cell, str) else cell for cell in row]
        for row in rows
    ]
    in_cells = [row for row in table if row and not isinstance(row, Text)]
    widths = [max(cell.cell_len for cell in column) for column in zip(*in_cells, strict=True)]
    indent = sum(widths[:-1]) + 3 * len(widths[:-1])
    below = width - indent < min(widths[-1], 24)
    if below:
        indent = 4

    lines = []
    for row in table:
        if isinstance(row, Text):
            lines.append(row)
            continue
        cells = [pad(cell, size, right=n in right) for n, (cell, size) in enumerate(zip(row, widths, strict=False))]
        start = Text("   ").join([*cells[:-1], Text()])
        last = cells[-1] if cells else Text()
        last.rstrip()  # Otherwise a short cell would be cut in the space behind it.
        if below and last:
            lines.append(start)
            start = Text(" " * indent)
        first, *others = last.wrap(_LAYOUT, width - indent) or [Text()]
        lines += [start + first, *(Text(" " * indent) + other for other in others)]
    for line in lines:
        line.rstrip()
    return lines


# What someone may type


def typed(text: str) -> Text:
    """Colour what is typed as it stands. The rest stands for something else."""
    colored = Text(text)
    colored.highlight_regex(r"\bminicomb [a-z]+|--[a-z-]+( rejected)?", "bold cyan")
    return colored


def offered(offers: Sequence[tuple[str, str]], width: int) -> list[Text]:
    """What one may want to do next, each with its command on lines of its own, so that it can be copied. One that is
    wider than the page goes on in the next line, as a shell reads it."""
    lines = []
    for does, command in offers:
        lines += [Text(f"{does}:"), *(typed(f"  {line}") for line in in_shell_lines(command, width - 2))]
    return lines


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


def only_option(id: str) -> Sequence[str]:
    return [f"--only={id}"] if id.startswith("-") else ["--only", id]


def as_argument(id: str) -> str:
    return f"-- {shlex.quote(id)}" if id.startswith("-") else shlex.quote(id)
