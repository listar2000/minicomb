"""Write docs/api/ from the docstrings, as `minicomb api` shows them: `uv run python scripts/api_pages.py`.

Exit with 1 if a file has changed or has to go, so that a commit and CI stop at a page that was out of date.
"""

import re
import sys
import textwrap
from collections.abc import Iterable, Mapping
from pathlib import Path

from minicomb.cli.api_page import LINK, Code, Entry, blocks, reference

FOLDER = Path(__file__).parents[1] / "docs/api"
FILES = {
    "Writing a pipeline": "pipelines.md",
    "Harbor tasks": "harbor.md",
    "Components": "components.md",
    "Writing a plug-in": "plugins.md",
}
QUOTES = "'\""
MADE = "<!-- scripts/api_pages.py makes this page from the docstrings in src/minicomb. Change them, not the page. -->"


def main() -> int:
    sections = reference()
    places = {
        each: f"{FILES[section]}#{_anchor(_title(each))}"
        for section, entries in sections.items()
        for entry in entries
        for each in (entry, *entry.parts)
        if each.module or each.short
    }
    assert len({*places.values()}) == len(places), "two headings would have the same link"
    links = {name: place for each, place in places.items() for name in each.names[:-1]}
    pages = {"README.md": _index(sections, places)}
    for section, entries in sections.items():
        pages[FILES[section]] = _page(section, entries, links)

    FOLDER.mkdir(exist_ok=True)
    old = [
        file.name
        for file in FOLDER.glob("*.md")
        if file.name not in pages and file.is_file() and MADE in file.read_text(encoding="utf-8")
    ]
    changed = []
    for name, text in pages.items():
        file = FOLDER / name
        if not file.exists() or file.read_text(encoding="utf-8") != text:
            file.write_text(text, encoding="utf-8")
            changed.append(name)
    if changed:
        print(f"docs/api/ was out of date. Written again: {', '.join(changed)}")
    if old:
        print(f"docs/api/ has pages that nothing makes any more. Remove them: {', '.join(old)}")
    return 1 if changed or old else 0


def _title(entry: Entry) -> str:
    """The heading. `class` and `@` keep `Step` and `step` apart, whose links would be the same."""
    if entry.module and entry.name[0].isupper() and (entry.call or entry.parts):
        return f"class {entry.name}"
    return entry.short.partition("(")[0] or entry.name


def _anchor(title: str) -> str:
    return re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-")


def _index(sections: Mapping[str, Iterable[Entry]], places: Mapping[Entry, str]) -> str:
    parts = [
        "# API reference",
        MADE,
        "Every public call of minicomb, with what it takes, what it costs and when it raises an error. To learn how "
        "the calls work together, read [Pipelines](../write/pipelines.md). `minicomb api` shows the same in a "
        "terminal, and `minicomb api copy` shows one call.",
    ]
    for section, entries in sections.items():
        rows = [
            f"| [`{each.short or each.name}`]({places[each]}) | {_escaped(each.summary)} |"
            for entry in entries
            for each in (entry, *entry.parts)
            if each in places
        ]
        parts += [f"## {section}", "\n".join(["| Name | What it is for |", "| --- | --- |", *rows])]
    return "\n\n".join(parts) + "\n"


def _page(section: str, entries: Iterable[Entry], links: Mapping[str, str]) -> str:
    parts = [f"# {section}", MADE, "[All names](README.md) has the list of this and the other pages."]
    for entry in entries:
        parts += [f"## {_title(entry)}", _code(f"from {entry.module} import {entry.name}\n\n{entry.call}".strip())]
        parts += _text(entry, links)
        if entry.kind and not entry.call and not entry.parts:
            parts.append(f"It is {'' if entry.kind[0] in QUOTES else 'a '}`{entry.kind}`.")
        elif entry.kind:
            parts.append(_linked(f"It is a kind of `{entry.kind}`.", entry, links))
        values = [part for part in entry.parts if not part.short]
        parts += ["\n".join(_value(part, links) for part in values)] if values else []
        for part in entry.parts:
            if part.short:
                parts += [f"### {_title(part)}", _code(part.call or f"{part.name}: {part.kind}"), *_text(part, links)]
    return "\n\n".join(parts) + "\n"


def _value(part: Entry, links: Mapping[str, str]) -> str:
    first, *more = _text(part, links) or [""]
    line = f"- `{part.name}{f': {part.kind}' if part.kind else ''}`" + (f": {first}" if first else "")
    return "\n\n".join([line, *(textwrap.indent(block, "  ") for block in more)])


def _text(entry: Entry, links: Mapping[str, str]) -> list[str]:
    return [
        _code(block.text, block.language)
        if isinstance(block, Code)
        else "\n".join(_linked(line, entry, links) for line in block)
        for block in blocks(entry.text)
    ]


def _linked(line: str, entry: Entry, links: Mapping[str, str]) -> str:
    """With links to the guides and to the other calls that it names."""
    line = re.sub(rf"`?{LINK.pattern}`?", r"[docs/\1](../\1)", line)

    def link(name: re.Match[str]) -> str:
        # In the text of a method, `check` is the one beside it before it is the public name.
        beside = f"{entry.owner or entry.name}.{name[1]}"
        place = links.get(beside) or links.get(name[1])
        return f"[{name[0]}]({place})" if place and place != links.get(entry.name) else name[0]

    return re.sub(r"`([\w.]+)`", link, line)


def _code(text: str, language: str = "python") -> str:
    return f"```{language}\n{text.rstrip()}\n```"


def _escaped(text: str) -> str:
    return text.replace("|", "\\|")


if __name__ == "__main__":
    sys.exit(main())
