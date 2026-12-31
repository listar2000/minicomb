"""What is probably a mistake in a run that is about to start. It does not have to be one, so the run starts anyway."""

from __future__ import annotations

import ast
import inspect
import time
import warnings
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from minicomb.engine.files.history import KEPT_S
from minicomb.engine.record.events import ItemState
from minicomb.engine.run.plugins import Plugins, services
from minicomb.engine.run.step import Step
from minicomb.errors import SettingsError, misspelling_of
from minicomb.settings import DEFAULT, Settings, misspelt


def doubts(pipeline: Step, settings: Settings, file: Path, overrides: Iterable[str]) -> list[str]:
    """Names in the settings that look like a misspelt one of the pipeline, and tables that the pipeline will miss when
    it comes to them. `file` is where the settings are, if it exists.

    Only the run can tell which agents it reaches. We look for names in the pipeline and the modules it imports
    from the same folder, directly or indirectly. Services are known as soon as the pipeline is imported.
    """
    found = [f"--set makes a new table {new}; did you mean {meant}?" for new, meant in misspelt(file, overrides)]
    tables: dict[str, Mapping[str, Any]] = {
        "agent": settings.agents,
        "llm": settings.llms,
        "decider": settings.deciders,
        "sandbox": settings.sandboxes,
    }
    source = Path(inspect.getsourcefile(inspect.unwrap(pipeline)) or "")
    needed = _names_in(source)
    for kind in ("agent", "llm", "decider"):
        names = [name for known, name in needed if known == kind and name not in tables[kind]]
        for name in tables[kind]:
            if (kind, name) not in needed and (meant := misspelling_of(name, names)):
                found.append(f'the settings have {kind} "{name}", but {needed[kind, meant]} has "{meant}"')

    for name in settings.services.keys() - services.keys():
        meant = misspelling_of(name, services.keys() - settings.services.keys())
        has = f'"{meant}"' if meant else "none of that name"
        found.append(f'the settings have service "{name}", but {source.name} has {has}')

    missing: dict[str, list[str]] = {}
    for (kind, name), filename in needed.items():
        if name not in tables[kind] and DEFAULT not in tables[kind]:
            missing.setdefault(filename, []).append(f"[{kind}.{name}]")
    for name in services.keys() - settings.services.keys():
        try:
            services[name].in_run({}, {}).check()
        except SettingsError:  # It has an option or a key that it cannot do without.
            missing.setdefault(source.name, []).append(f"[service.{name}]")
    if missing:
        uses = " and ".join(f"{filename} uses {', '.join(names)}" for filename, names in missing.items())
        where = "" if file.exists() else f"; there is no {file} here"
        found.append(f"{uses}, which the settings do not have{where}")
    return found


async def doubts_about_models(settings: Settings) -> list[str]:
    """Models of agents that their service does not seem to have, and services that do not answer.

    The agent may work all the same: its sandbox can reach what this machine cannot, and its harness may ask for the
    model under another name.
    """
    plugins = Plugins(settings)
    models: dict[str, dict[str, None]] = {}
    for agent in settings.agents.values():
        if agent.model and ":" not in settings.provider(agent.provider).use:  # A plug-in of minicomb.
            models.setdefault(agent.provider, {})[agent.model] = None
    found = []
    for alias, used in models.items():
        provider = plugins.get("provider", alias)
        try:
            doubts = (await provider.doubts(used)).values()
        except SettingsError as error:
            doubts = [str(error)]
        found += [f"provider.{alias}: {doubt}" for doubt in dict.fromkeys(doubts)]
    return found


def doubts_about_saves(settings: Settings, items: Mapping[str, ItemState]) -> list[str]:
    """What is lost because the save of one of the `items` that are about to go on has expired."""
    expired = {id: item.kept.expired(time.time()) for id, item in items.items()}
    gone = [id for id, calls in expired.items() if calls]
    if not gone:
        return []
    whose = f"{', '.join(gone[:5])}{f' and {len(gone) - 5} more' if gone[5:] else ''}"
    return [
        f"{settings.sandbox(DEFAULT).use} kept the files of {whose} for {KEPT_S // 86400} days, and that is over; so "
        f"up to {sum(expired.values())} finished calls and replies are made again, and paid for again"
    ]


def _names_in(source: Path) -> dict[tuple[str, str], str]:
    """The file that first names each agent, LLM or decider.

    Follow imports by file stem, with or without one leading dot.
    """
    found: dict[tuple[str, str], str] = {}
    seen, todo = set(), [source.name]
    while todo:
        file = todo.pop()
        if file in seen:
            continue
        seen.add(file)
        try:
            with warnings.catch_warnings(action="ignore"):
                tree = ast.parse((source.parent / file).read_bytes())
        except (OSError, SyntaxError, ValueError, RecursionError):
            continue
        for node in ast.walk(tree):
            match node:
                case ast.Import(names=modules) | ast.ImportFrom(level=1, module=None, names=modules):
                    todo.extend(f"{module.name}.py" for module in modules)
                case ast.ImportFrom(level=0 | 1, module=str(module)):
                    todo.append(f"{module}.py")
                case ast.Call(
                    func=ast.Name(id=("Agent" | "LLM" | "Decider") as kind)
                    | ast.Attribute(attr=("Agent" | "LLM" | "Decider") as kind),
                    args=[ast.Constant(value=str(name)), *_],
                ):
                    found.setdefault((kind.lower(), name), file)
    return found
