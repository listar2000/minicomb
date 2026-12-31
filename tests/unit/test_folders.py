"""Imports in `src/minicomb` go only the way that docs/dev/architecture.md says."""

import ast
import re
from pathlib import Path

import pytest

import minicomb
from minicomb.engine.layers import MODULES

SOURCE = Path(__file__).parents[2] / "src/minicomb"
FILES = sorted(path.relative_to(SOURCE).as_posix() for path in SOURCE.rglob("*.py"))
FILES.remove("__init__.py")  # It passes on names from everywhere.

PUBLIC = "|".join(minicomb.__all__)
SHARED = "archive|errors|folders|patterns|protocols|providers|settings|shell|waiting|workspace"
EVENTS = "(events|parts|shortfall|stages)"
NEEDED = r"protocols\.Usage|providers\.ProviderSettings|settings\.AgentSettings"
"""What a service that runs agents needs beside the public names. So `harbor.py` uses nothing that others can't."""
PLUGINS = r"(archive|errors|protocols|shell|waiting)\b|(providers|settings)\.\w*Settings$"
HARBOR = rf"({PUBLIC}|harbor\.(Trials|solve|valid|oracle_passes|noop_fails|solution_fails))$"
PAGES = ("display", "run_page", "graph_page", "item_page")
MAY_IMPORT = {
    **{f"{name}.py": rf"({SHARED})\b" for name in SHARED.split("|")},
    "engine": rf"({SHARED}|engine)\b",
    "pipeline": rf"({SHARED}|engine|pipeline)\b",
    "components/__init__.py": rf"({PUBLIC})$",
    **{f"components/{name}.py": HARBOR for name in ("harbor", "quality")},
    "harbor.py": rf"({PUBLIC}|{NEEDED}|plugins\.trials\.harbor\.HarborRunner)$",
    "cli": rf"({SHARED}|engine|cli)\b",
    "cli/api_page.py": rf"({SHARED}|Check|Service|cli)\b",
    **{f"cli/{name}.py": rf"({SHARED}|engine\.{EVENTS}|cli)\b" for name in PAGES},
    "plugins": PLUGINS,
    "plugins/trials/harbor.py": rf"{PLUGINS}|harbor\.Trial$",
}


@pytest.mark.parametrize("file", FILES)
def test_a_file_imports_only_from_where_it_may(file):
    allowed = MAY_IMPORT.get(file) or MAY_IMPORT[file.split("/")[0]]
    for node in ast.walk(ast.parse((SOURCE / file).read_text())):
        if isinstance(node, ast.Import | ast.ImportFrom):
            module = f"{node.module}." if isinstance(node, ast.ImportFrom) else ""
            for name in (module + each.name for each in node.names):
                assert name.split(".")[0] != "minicomb" or re.match(allowed, name.removeprefix("minicomb.")), name


def test_what_runs_on_a_machine_works_with_python_3_9():
    """Its `isinstance` takes a tuple of types, and raises an error for `A | B`."""
    for module in MODULES:
        for node in ast.walk(ast.parse((SOURCE / f"{module}.py").read_text(), feature_version=(3, 9))):
            if isinstance(node, ast.Call) and ast.unparse(node.func) == "isinstance":
                assert not isinstance(node.args[1], ast.BinOp), ast.unparse(node)
