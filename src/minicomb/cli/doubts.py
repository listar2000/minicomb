"""What is probably a mistake in a run that is about to start. It does not have to be one, so the run starts anyway."""

from __future__ import annotations

import ast
import inspect
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from minicomb.engine.step import Step
from minicomb.errors import misspelling_of
from minicomb.settings import DEFAULT, Settings, misspelt


def doubts(pipeline: Step, settings: Settings, file: Path, overrides: Iterable[str]) -> list[str]:
    """Names in the settings that look like a misspelt one of the pipeline, and tables that the pipeline will miss when
    it comes to them. `file` is where the settings are, if it exists."""
    found = [f"--set makes a new table {new}; did you mean {meant}?" for new, meant in misspelt(file, overrides)]
    tables: dict[str, Mapping[str, Any]] = {
        "agent": settings.agents,
        "llm": settings.llms,
        "endpoint": settings.endpoints,
        "sandbox": settings.sandboxes,
    }
    needed = _names_in(pipeline)
    for kind in ("agent", "llm"):
        names = [name for known, name in needed if known == kind and name not in tables[kind]]
        for name in tables[kind]:
            if (kind, name) not in needed and (meant := misspelling_of(name, names)):
                found.append(f'the settings have {kind} "{name}", but the pipeline has "{meant}"')

    missing: dict[str, None] = {}
    for kind, name in needed:  # It grows, because an agent needs an endpoint too.
        table = tables[kind].get(name) or tables[kind].get(DEFAULT)
        if table is None:
            missing[f"[{kind}.{name}]"] = None
        elif kind in ("agent", "llm"):
            needed.append(("endpoint", table.endpoint))
            # A solver has a `sandbox` too, but only as a default that nobody reads.
            if kind == "agent" and table.sandbox != DEFAULT:
                needed.append(("sandbox", table.sandbox))
    if missing:
        where = "" if file.exists() else f"; there is no {file} here"
        found.append(f"the pipeline needs {', '.join(missing)}, which the settings do not have{where}")
    return found


def _names_in(pipeline: Step) -> list[tuple[str, str]]:
    """The agents and LLMs that the file of the pipeline makes, as far as their names are written there."""
    source = inspect.getsourcefile(inspect.unwrap(pipeline))
    found: dict[tuple[str, str], None] = {}
    for node in ast.walk(ast.parse(Path(source).read_bytes())) if source else ():
        match node:
            case ast.Call(
                func=ast.Name(id=("Agent" | "LLM") as kind) | ast.Attribute(attr=("Agent" | "LLM") as kind),
                args=[ast.Constant(value=str(name)), *_],
            ):
                found[kind.lower(), name] = None
    return [*found]
