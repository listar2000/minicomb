"""Imports in `src/minicomb` go only the way that docs/dev/architecture.md says."""

import ast
import re
from pathlib import Path

import pytest

SOURCE = Path(__file__).parents[2] / "src/minicomb"
SHARED = "errors|protocols|settings|workspace"


@pytest.mark.parametrize(
    ("files", "allowed"),
    [
        ("[!_h]*.py", rf"({SHARED})\b"),
        ("engine/**/*.py", rf"({SHARED}|engine)\b"),
        ("pipeline/**/*.py", rf"({SHARED}|engine|pipeline)\b"),
        ("harbor.py", rf"({SHARED}|engine|pipeline)\b"),
        ("cli/**/*.py", rf"({SHARED}|engine|cli)\b"),
        ("plugins/**/*.py", r"(errors|protocols)\b|settings\.\w*Settings$"),
    ],
)
def test_a_file_imports_only_from_where_it_may(files, allowed):
    for file in SOURCE.glob(files):
        for node in ast.walk(ast.parse(file.read_text())):
            if isinstance(node, ast.Import | ast.ImportFrom):
                module = f"{node.module}." if isinstance(node, ast.ImportFrom) else ""
                for name in (module + each.name for each in node.names):
                    assert not name.startswith("minicomb.") or re.match(allowed, name.removeprefix("minicomb.")), name
