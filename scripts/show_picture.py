"""Draw .github/images/show.svg for the README, as `minicomb show` prints it: `uv run python scripts/show_picture.py`.

What happened is in show_picture.jsonl: the events of a real run, without what the agents wrote. The code of today makes
the page from them. The run is older than versions and names,
so these were made afterwards, the versions from the same files.

The font stays in the picture. It has the weights 500 to 700 of ASCII, `·` and `…`.

Exit with 1 if the picture has changed, so that a commit and CI stop at one that was out of date.
"""

import json
import re
import sys
from html import escape
from pathlib import Path
from unittest.mock import patch

from rich.console import Console
from rich.text import Text

from minicomb.cli.output import describe_item
from minicomb.engine.record.events import Event, fold
from minicomb.engine.record.parts import Parts
from minicomb.engine.record.record import OUTPUT, Record

EVENTS = Path(__file__).with_suffix(".jsonl")
PICTURE = Path(__file__).parents[1] / ".github/images/show.svg"
RECORD = Record(Path("records/runs/quiet-amber-fox"))
COLUMNS = 80

WIDTH, INSET, SIZE, LINE = 880, 32, 18, 26
COLUMN = 0.6 * SIZE
STYLE = f"""\
  text {{ font: 500 {SIZE}px 'JetBrains Mono', ui-monospace, Consolas, monospace }}
  text {{ fill: #fffaf0; text-rendering: geometricPrecision }}
  path {{ fill: none; stroke: #fffaf0; stroke-width: 2.5; stroke-linecap: round; stroke-linejoin: round }}
  text.bold {{ font-weight: 700 }}
  text.dim {{ fill: #d9cca8 }}
  text.yellow {{ fill: #ffca34 }}
  path.yellow {{ stroke: #ffca34 }}"""
LOOKS = {"bold", "dim", "yellow", "green"}
"""What the page can have. Green looks like the rest."""
MARKS = {"✓": "m1 -6 4 5 6 -10", "✗": "m1 -11 8 10 m0 -10 -8 10"}


def main() -> int:
    old = PICTURE.read_text(encoding="utf-8")
    new = picture(page(), font=re.findall("@font-face.*", old)[0])
    if new == old:
        return 0
    PICTURE.write_text(new, encoding="utf-8")
    print(".github/images/show.svg was out of date and is drawn again. Does the README still say what it shows?")
    return 1


def page() -> list[Text]:
    """The command, and what it prints into a terminal."""
    events = [Event(**json.loads(line)) for line in EVENTS.read_text(encoding="utf-8").splitlines()]
    item = events[0].item or ""
    terminal = patch("minicomb.cli.output.width_here", return_value=COLUMNS)
    folders = patch.object(Record, "folders", return_value={OUTPUT: RECORD.folder(item) / OUTPUT})
    with terminal, folders:
        printed = describe_item(RECORD, fold(events), Parts(item, events))
    return [Text(f"$ minicomb show {item}"), *printed]


def picture(page: list[Text], font: str) -> str:
    height = 2 * INSET + LINE * len(page)
    size = f'width="{WIDTH}" height="{height}"'
    return "\n".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height}" {size}>',
            "<!-- scripts/show_picture.py draws this. JetBrains Mono has the SIL Open Font License 1.1. -->",
            f"<style>\n  {font}\n{STYLE}\n</style>",
            f'<rect {size} rx="11" fill="#231b0e"/>',
            *(element for n, line in enumerate(page) for element in drawn(line, INSET + LINE * n + SIZE)),
            "</svg>\n",
        ]
    )


def drawn(line: Text, y: int) -> list[str]:
    """The words of a line, each where its column begins, so that all lines up in any font."""
    elements, column = [], 0
    for text, style, _ in Text.assemble(line).render(Console()):
        looks = str(style or "none").replace("none", "").split()
        assert LOOKS.issuperset(looks), f"{looks} has no look here yet"
        look = f' class="{" ".join(looks)}"' if looks else ""
        for words in re.finditer(r"\S+( \S+)*", text):
            x = INSET + COLUMN * (column + words.start())
            if mark := MARKS.get(words[0]):
                elements.append(f'<path{look} d="M{x:g} {y}{mark}"/>')
            else:
                assert re.fullmatch("[ -~·…]+", words[0]), f"the font does not have all of {words[0]}"
                elements.append(f'<text{look} x="{x:g}" y="{y}">{escape(words[0], quote=False)}</text>')
        column += len(text)
    assert COLUMN * column <= WIDTH - 2 * INSET, f"the picture is too narrow for {line.plain!r}"
    return elements


if __name__ == "__main__":
    sys.exit(main())
