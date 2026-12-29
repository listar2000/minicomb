"""Read office files as text, and look up the facts of a rubric in them.

python3 office.py text FOLDER OUT writes each file of FOLDER as text into OUT.
python3 office.py facts RUBRIC FOLDER prints which facts of the rubric code finds in the files of FOLDER.
"""

import csv
import functools
import json
import re
import subprocess
import sys
import tempfile
import zipfile
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from itertools import groupby
from pathlib import Path

NUMBER = re.compile(r"(?<![\w.,])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?:\s*(thousand|million|billion|bn|[kmb])\b)?", re.I)
SCALES = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9}
ERRORS = ("#REF!", "#NAME?", "#VALUE!", "#DIV/0!", "#N/A", "#NUM!", "#NULL!", "Err:")
# LibreOffice keeps the results that a workbook brings along, unless its settings say that it always recalculates.
ALWAYS_RECALCULATE = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry"><item oor:path="/org.openoffice.Office.Calc/Formula/Load">
<prop oor:name="OOXMLRecalcMode" oor:op="fuse"><value>0</value></prop></item></oor:items>
"""


@dataclass(frozen=True)
class Place:
    """A paragraph or a cell, with the words that tell a reader what it is about."""

    text: str
    around: tuple[str, ...]
    """Its heading and its paragraph, or in a table its title, its row and texts above it in its column."""
    numbers: dict[float, int]
    line: str
    """The line of the document that has it."""
    start: int
    """Where it starts in this line."""
    is_formula: bool = False


@dataclass(frozen=True)
class Cell:
    text: str
    shown: str
    numbers: dict[float, int]
    is_formula: bool = False


@dataclass
class Document:
    lines: list[str] = field(default_factory=list)
    starts: list[int] = field(default_factory=lambda: [0])
    """The first line of each part: a sheet, a slide, a table, or the text under a heading."""
    places: list[Place] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    """Cells of a workbook whose formula gives an error."""

    def start_part(self, title: str = "") -> None:
        self.starts.append(len(self.lines))
        if title:
            self.lines += ["", title]

    def add_text(self, text: str, heading: str = "", mark: str = "") -> None:
        if text := " ".join(text.split()):
            self.lines.append(mark + text)
            self.places.append(Place(text, (heading, text), numbers_in(text), mark + text, len(mark)))

    def add_table(self, title: str, rows: Iterable[dict[int, Cell]]) -> None:
        """Each row has its cells by the number of their column."""
        above: dict[int, list[str]] = defaultdict(list)
        labels: dict[int, str] = defaultdict(str)
        for cells in rows:
            row = " ".join(cell.text for cell in cells.values())
            line = " | ".join(cell.shown for cell in cells.values())
            self.lines.append(line)
            start = 0
            for column, cell in cells.items():
                if cell.shown:
                    around = (title, row, labels[column])
                    self.places.append(Place(cell.text, around, cell.numbers, line, start, cell.is_formula))
                start += len(cell.shown) + len(" | ")
            for column, cell in cells.items():
                if re.search("[A-Za-z]", cell.text):
                    above[column].append(cell.text)
                    del above[column][3:-3]  # The first three say what the column is, and the last three what is near.
                    labels[column] = " ".join(above[column])


def numbers_in(text: str) -> dict[float, int]:
    """Every number, and also what it is with the "million" that follows it, with its position."""
    found = {}
    for match in NUMBER.finditer(text):
        whole, part, scale = match.groups("")
        number = float(whole.replace(",", "") + part)
        found |= {number: match.start(), number * SCALES.get(scale.lower(), 1): match.start()}
    return found


def read(path: Path) -> Document:
    """A file that is missing, broken or of another kind raises an error."""
    readers = {".xlsx": _xlsx, ".docx": _docx, ".pptx": _pptx, ".pdf": _pdf, ".csv": _csv, ".md": _text, ".txt": _text}
    document = Document()
    readers[path.suffix.lower()](path, document)
    if not document.places:
        raise ValueError(f"{path.name} has no text")
    return document


def _xlsx(path: Path, document: Document) -> None:
    from openpyxl import load_workbook

    with tempfile.TemporaryDirectory() as folder:
        results = load_workbook(_convert(path, "xlsx", folder), data_only=True)
    book = load_workbook(path)
    for name, same in zip(book.sheetnames, results.sheetnames, strict=True):  # LibreOffice shortens long names.
        sheet = book[name]
        hidden = "" if sheet.sheet_state == "visible" else " (hidden)"
        locked = " (locked)" if hasattr(sheet, "_cells") and sheet.protection.sheet else ""
        document.start_part(f'Sheet "{name}"{hidden}{locked}')
        if hasattr(sheet, "_cells"):  # A sheet that is only a chart has none.
            document.add_table(name, _rows(name, sheet._cells, results[same]._cells, document.errors))
        document.lines += [_drawing(each) for each in (*sheet._charts, *getattr(sheet, "_images", ()))]
    with zipfile.ZipFile(path) as file:
        drawings = [file.read(name) for name in file.namelist() if name.startswith("xl/drawings/drawing")]
    if any(re.search(rb"<xdr:sp[ >]", drawing) for drawing in drawings):
        document.lines.append("[The workbook has text boxes or shapes, which are not shown.]")


def _drawing(each: object) -> str:
    """A picture, or a chart with the cells whose values it shows."""
    series = [one for part in getattr(each, "_charts", ()) for one in part.series]
    values = [getattr(one.val or one.yVal, "numRef", None) for one in series]
    cells = ", ".join(value.f for value in values if value)
    return f"[{type(each).__name__}{cells and f' of {cells}'}]"


def _rows(name: str, cells: dict, results: dict, errors: list[str]) -> Iterable[dict[int, Cell]]:
    for _, row in groupby(sorted(cells), lambda at: at[0]):
        shown = {}
        for at in row:
            cell, look = cells[at], cells[at].number_format
            text, formula = _shown(results[at].value if at in results else None), _formula(cell.value)
            if not text and not formula and not cell.comment:
                continue
            numbers = numbers_in(text)
            if "%" in look:
                numbers |= {100 * number: at for number, at in numbers.items()}
            if text.startswith(ERRORS):
                errors.append(f"{name}!{cell.coordinate} is {text}")
            parts = [f"{cell.coordinate}: {text}", "" if look == "General" else f"[{look}]", formula]
            if cell.comment:
                parts.append(f"(comment: {_shown(cell.comment.text)})")
            shown[at[1]] = Cell(text, " ".join(filter(None, parts)), numbers, bool(formula))
        if shown:
            yield shown


def _formula(value: object) -> str:
    """The formula of a cell, if it uses a cell or a name. `=48210` and `=ROUND(48210, 0)` do not."""
    formula = getattr(value, "text", value)
    if hasattr(value, "r1"):  # A data table of Excel, which tries several inputs.
        return f"{{=TABLE({value.r1}, {value.r2})}} in {value.ref}"
    if not isinstance(formula, str) or not re.match(r"=.*[A-Za-z]", re.sub(r'\w+\(|"[^"]*"', "", formula), re.S):
        return ""
    return formula if formula is value else f"{{{formula}}} in {value.ref}"  # An array formula, as Excel shows it.


def _shown(value: object) -> str:
    if isinstance(value, datetime | date):
        return value.isoformat()[:10]
    if isinstance(value, float):
        return f"{value:.10g}" if abs(value) < 1e9 else f"{value:.2f}"
    return "" if value is None else " ".join(str(value).split())


def _docx(path: Path, document: Document) -> None:
    import docx
    from docx.oxml import parse_xml
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    def words(cell) -> str:  # Also those of a table inside the cell.
        return " ".join(Paragraph(each, cell).text for each in cell._tc.iter(qn("w:p")))

    file = docx.Document(str(path))
    with tempfile.TemporaryDirectory() as folder:
        [pages] = re.findall(r"Pages:\s+(\d+)", _run("pdfinfo", str(_convert(path, "pdf", folder))))
    document.lines.append(f"[printed by LibreOffice, this has {pages} pages]")
    for link in file.part.rels.values():
        kind = link.reltype.rpartition("/")[2]
        if kind in ("header", "footer", "footnotes", "endnotes", "comments"):
            for paragraph in _as_accepted(parse_xml(link.target_part.blob)).iter(qn("w:p")):
                document.add_text(Paragraph(paragraph, file).text, mark=f"({kind}) ")
    _as_accepted(file.element.body)
    document.start_part()
    heading = last = ""
    for block in file.iter_inner_content():
        if isinstance(block, Table):
            document.start_part()
            rows = [[words(cell) for cell in row.cells] for row in block.rows]
            document.add_table(f"{heading} {last}", _plain_rows(rows))
            document.start_part()
        else:
            style = block.style.name if block.style else ""
            is_heading = style.startswith(("Heading", "Title"))
            if is_heading:
                document.start_part()
            mark = "## " if is_heading else "- " if style.startswith("List") else ""
            document.add_text(block.text, heading, mark)
            for box in block._element.xpath(".//w:txbxContent//w:p"):
                document.add_text(Paragraph(box, file).text, heading, "(text box) ")
            if is_heading:
                heading = block.text
            last = block.text or last
        for picture in block._element.xpath(".//wp:docPr"):
            document.lines.append(f"[picture: {picture.get('descr') or picture.get('name')}]")
        if block._element.xpath(".//*[local-name()='oMath']"):
            document.lines.append("[an equation, which is not shown]")


def _as_accepted(xml):
    """Word's XML as if all tracked changes were accepted, with the text of content controls like any other."""
    from docx.oxml.ns import qn

    old_drawings = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
    for each in list(xml.iter(qn("w:del"), qn("w:moveFrom"), old_drawings)):
        each.getparent().remove(each)
    wrappers = ("w:ins", "w:moveTo", "w:smartTag", "w:customXml", "w:sdt", "w:sdtContent")
    for each in list(xml.iter(*map(qn, wrappers))):
        for child in list(each):
            each.addprevious(child)
        each.getparent().remove(each)
    return xml


def _pptx(path: Path, document: Document) -> None:
    import pptx

    for number, slide in enumerate(pptx.Presentation(str(path)).slides, start=1):
        title = slide.shapes.title.text_frame.text if slide.shapes.title else ""
        document.start_part(f"Slide {number}{' (hidden)' if slide._element.get('show') == '0' else ''}")
        _shapes(slide.shapes, title, document)
        if slide.has_notes_slide and (notes := slide.notes_slide.notes_text_frame):
            document.add_text(notes.text, title, "(notes) ")


def _shapes(shapes, title: str, document: Document) -> None:
    for shape in shapes:
        if hasattr(shape, "shapes"):
            _shapes(shape.shapes, title, document)
        elif shape.has_text_frame:
            for paragraph in shape.text_frame.paragraphs:
                document.add_text("".join(run.text for run in paragraph.runs), title)
        elif shape.has_table:
            document.add_table(title, _plain_rows([[cell.text for cell in row.cells] for row in shape.table.rows]))
        else:
            document.lines.append(f"[{shape.name}, which is not shown]")


def _pdf(path: Path, document: Document) -> None:
    pages = _run("pdftotext", "-layout", str(path), "-").removesuffix("\f").split("\f")
    document.lines.append(f"[{len(pages)} pages, without their pictures and charts]")
    _paragraphs(pages, document)


def _text(path: Path, document: Document) -> None:
    _paragraphs(re.split(r"\n(?=#)", path.read_text()), document)


def _paragraphs(parts: list[str], document: Document) -> None:
    """Keeps the lines as they are, because the columns of a table in a PDF are only spaces."""
    for part in parts:
        document.start_part()
        for block in re.split(r"\n\s*\n", part):
            around = " ".join(block.split())
            for line in filter(str.strip, block.splitlines()):
                document.lines.append(line.rstrip())
                text = " ".join(line.split())
                document.places.append(Place(text, ("", around), numbers_in(text), text, 0))
            document.lines.append("")


def _csv(path: Path, document: Document) -> None:
    with path.open(newline="", encoding="utf-8-sig") as file:
        document.add_table("", _plain_rows(csv.reader(file)))


def _plain_rows(rows: Iterable[list[str]]) -> Iterable[dict[int, Cell]]:
    for row in rows:
        texts = [_shown(text) for text in row]
        yield {column: Cell(text, text, numbers_in(text)) for column, text in enumerate(texts)}


def _convert(path: Path, kind: str, folder: str) -> Path:
    settings = Path(folder, "profile", "user", "registrymodifications.xcu")
    settings.parent.mkdir(parents=True)
    settings.write_text(ALWAYS_RECALCULATE)
    _run("soffice", "--headless", f"-env:UserInstallation=file://{folder}/profile", "--convert-to", kind,
         "--outdir", folder, str(path))  # fmt: skip
    return Path(folder, f"{path.stem}.{kind}")


def _run(*command: str) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=180).stdout


def look_up(criterion: dict, documents: dict[str, Document]) -> list[tuple[str, Place, int]]:
    """The places that fit the `check` of a criterion, each with the name of its file and the position in its line of
    what fits. One can fit by chance."""
    check = criterion["check"]
    wanted, texts = abs(check.get("number", 0)), [_plain(text) for text in check.get("text", ())]
    units = (1, 1e3, 1e6, 1e-3, 1e-6) if check.get("money") else (1,)  # In full, in thousands or in millions.
    found = []
    for name, document in documents.items():
        if criterion.get("file") not in (None, name):
            continue
        for place in document.places:
            if check.get("formula") and not place.is_formula:
                continue
            if not all(any(_matches(word, text) for text in place.around) for word in check.get("near", ())):
                continue
            fits = [_plain(place.text).find(text) for text in texts if text in _plain(place.text)]
            for number, at in place.numbers.items() if "number" in check else ():
                if any(abs(number * unit - wanted) <= check["tolerance"] for unit in units):
                    fits.append(at)
            if fits:
                found.append((name, place, place.start + min(fits)))
    return found


@functools.cache  # All cells of a row have the same row around them.
def _matches(word: str, text: str) -> bool:
    return bool(re.search(word, text, re.I))


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()


def main(command: str, first: str, second: str) -> None:
    if command == "text":
        for path in sorted(Path(first).iterdir()):
            document = read(path)
            Path(second).mkdir(parents=True, exist_ok=True)
            Path(second, f"{path.name}.txt").write_text("\n".join(document.lines).strip() + "\n")
            for error in document.errors:
                print(f"{path.name}: {error}")
    elif command == "facts":
        rubric = json.loads(Path(first).read_text())
        documents = {path.name: read(path) for path in sorted(Path(second).iterdir())}
        criteria = [each for each in rubric["criteria"] if "check" in each]
        if not documents.keys() >= set(rubric["deliverables"]):  # Other files, so ask as if they had those names.
            criteria = [{**each, "file": None} for each in criteria]
        facts = {each["id"]: look_up(each, documents) for each in criteria}
        print(json.dumps({name: bool(found) for name, found in facts.items()}, indent=1))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(*sys.argv[1:])
