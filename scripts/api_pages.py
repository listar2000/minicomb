"""Write docs/api/ from the docstrings, as `minicomb api` shows them: `uv run python scripts/api_pages.py`.

Exit with 1 if a file has changed, so that a commit and CI stop at a page that was out of date.
"""

import re
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path

from minicomb.cli.api_page import LINK, Entry, blocks, reference

FOLDER = Path(__file__).parents[1] / "docs/api"
FILES = {"Writing a pipeline": "pipelines.md", "Harbor tasks": "harbor.md", "Writing a plug-in": "plugins.md"}
MADE = "<!-- scripts/api_pages.py makes this page from the docstrings in src/minicomb. Change them, not the page. -->"


def main() -> int:
    sections = reference()
    everything = [each for entries in sections.values() for entry in entries for each in (entry, *entry.parts)]
    places = {
        id(each): f"{FILES[section]}#{_anchor(_title(each))}"
        for section, entries in sections.items()
        for entry in entries
        for each in (entry, *entry.parts)
        if each.module or each.short
    }
    assert len({*places.values()}) == len(places), "two headings would have the same link"
    links = {name: places[id(each)] for each in everything if id(each) in places for name in each.names[:-1]}
    pages = {"README.md": _index(sections, places)}
    for section, entries in sections.items():
        pages[FILES[section]] = _page(section, entries, links)

    FOLDER.mkdir(exist_ok=True)
    changed = [file.name for file in FOLDER.iterdir() if file.name not in pages]
    for name in changed:
        (FOLDER / name).unlink()
    for name, text in pages.items():
        file = FOLDER / name
        if not file.exists() or file.read_text(encoding="utf-8") != text:
            file.write_text(text, encoding="utf-8")
            changed.append(name)
    if changed:
        print(f"docs/api/ was out of date. Written again: {', '.join(changed)}")
    return 1 if changed else 0


def _title(entry: Entry) -> str:
    """The heading. `class` and `@` keep `Step` and `step` apart, whose links would be the same."""
    return (
        f"class {entry.name}"
        if entry.module and entry.name[0].isupper()
        else entry.short.partition("(")[0] or entry.name
    )


def _anchor(title: str) -> str:
    return re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-")


def _index(sections: Mapping[str, Iterable[Entry]], places: Mapping[int, str]) -> str:
    parts = [
        "# API reference",
        MADE,
        "Every public call of minicomb, with what it takes, what it costs and when it raises an error. To learn how "
        "the calls work together, read [Pipelines](../pipelines.md). `minicomb api` shows the same in a terminal, and "
        "`minicomb api copy` shows one call.",
    ]
    for section, entries in sections.items():
        rows = [
            f"| [`{each.short or each.name}`]({places[id(each)]}) | {_escaped(each.summary)} |"
            for entry in entries
            for each in (entry, *entry.parts)
            if id(each) in places
        ]
        parts += [f"## {section}", "\n".join(["| Name | What it is for |", "| --- | --- |", *rows])]
    return "\n\n".join(parts) + "\n"


def _page(section: str, entries: Iterable[Entry], links: Mapping[str, str]) -> str:
    parts = [f"# {section}", MADE, "[All names](README.md) has the list of this and the other pages."]
    for entry in entries:
        parts += [f"## {_title(entry)}", _code(f"from {entry.module} import {entry.name}\n\n{entry.call}".strip())]
        parts += _text(entry, links)
        if entry.kind and not entry.call and not entry.parts:
            parts.append(f"It is a `{entry.kind}`.")
        values = [part for part in entry.parts if not part.short]
        parts += ["\n".join(_value(part, links) for part in values)] if values else []
        for part in entry.parts:
            if part.short:
                parts += [f"### {_title(part)}", _code(part.call or f"{part.name}: {part.kind}"), *_text(part, links)]
    return "\n\n".join(parts) + "\n"


def _value(part: Entry, links: Mapping[str, str]) -> str:
    kind = f": {part.kind}" if part.kind else ""
    text = " ".join(" ".join(each) for each in blocks(part.text) if not isinstance(each, str))
    return f"- `{part.name}{kind}`" + (f": {_linked(text, part, links)}" if text else "")


def _text(entry: Entry, links: Mapping[str, str]) -> list[str]:
    return [
        _code(block) if isinstance(block, str) else "\n".join(_linked(line, entry, links) for line in block)
        for block in blocks(entry.text)
    ]


def _linked(line: str, entry: Entry, links: Mapping[str, str]) -> str:
    """With links to the guides and to other calls that it names in full."""
    line = LINK.sub(r"[docs/\1](../\1)", line)
    return re.sub(
        r"`([\w.]+)`",
        lambda name: f"[{name[0]}]({links[name[1]]})" if name[1] in links and name[1] not in entry.names else name[0],
        line,
    )


def _code(text: str) -> str:
    return f"```python\n{text.rstrip()}\n```"


def _escaped(text: str) -> str:
    return text.replace("|", "\\|")


if __name__ == "__main__":
    sys.exit(main())
