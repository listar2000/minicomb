"""What the docs promise about themselves."""

import re
from pathlib import Path

DOCS = Path(__file__).parents[2] / "docs"


def test_the_glossary_is_in_alphabetical_order():
    terms = re.findall(r"^##+ (.+)$", (DOCS / "glossary.md").read_text(), re.MULTILINE)
    assert terms == sorted(terms, key=str.casefold)
