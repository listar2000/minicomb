"""What is probably a mistake in a run that is about to start. It does not have to be one, so the run starts anyway."""

from __future__ import annotations

import ast
import inspect
import time
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path
from typing import Any

from minicomb.engine.history import KEPT_S
from minicomb.engine.plugins import Plugins, services
from minicomb.engine.record import Record
from minicomb.engine.step import Step
from minicomb.errors import SettingsError, misspelling_of
from minicomb.settings import DEFAULT, Settings, misspelt


def doubts(pipeline: Step, settings: Settings, file: Path, overrides: Iterable[str]) -> list[str]:
    """Names in the settings that look like a misspelt one of the pipeline, and tables that the pipeline will miss when
    it comes to them. `file` is where the settings are, if it exists.

    Which agents a run comes to shows only when it does, so these are the ones that the pipeline's file names. A service
    is known as soon as the file is imported.
    """
    found = [f"--set makes a new table {new}; did you mean {meant}?" for new, meant in misspelt(file, overrides)]
    tables: dict[str, Mapping[str, Any]] = {
        "agent": settings.agents,
        "llm": settings.llms,
        "sandbox": settings.sandboxes,
    }
    source = Path(inspect.getsourcefile(inspect.unwrap(pipeline)) or "")
    needed = _names_in(source)
    for kind in ("agent", "llm"):
        names = [name for known, name in needed if known == kind and name not in tables[kind]]
        for name in tables[kind]:
            if (kind, name) not in needed and (meant := misspelling_of(name, names)):
                found.append(f'the settings have {kind} "{name}", but {source.name} has "{meant}"')

    for name in settings.services.keys() - services.keys():
        meant = misspelling_of(name, services.keys() - settings.services.keys())
        has = f'"{meant}"' if meant else "none of that name"
        found.append(f'the settings have service "{name}", but {source.name} has {has}')

    missing: dict[str, None] = {}
    for kind, name in needed:  # It grows, because an agent needs a sandbox too.
        table = tables[kind].get(name) or tables[kind].get(DEFAULT)
        if table is None:
            missing[f"[{kind}.{name}]"] = None
        # Without a table of its own, `default` may be missing: a solver has that value too, and uses none.
        elif kind == "agent" and table.sandbox != DEFAULT:
            needed.append(("sandbox", table.sandbox))
    for name in services.keys() - settings.services.keys():
        try:
            services[name].in_run({}, {}).check()
        except SettingsError:  # It has an option or a key that it cannot do without.
            missing[f"[service.{name}]"] = None
    if missing:
        where = "" if file.exists() else f"; there is no {file} here"
        found.append(f"{source.name} uses {', '.join(missing)}, which the settings do not have{where}")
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


def doubts_about_saves(settings: Settings, out: Path | None, items: Collection[str]) -> list[str]:
    """What an item loses when its machine ends, if the sandbox provider cannot save it, and what is lost already,
    because a save in the record `out` has expired. `items` are those that are about to run."""
    found = []
    use, provider = settings.sandbox(DEFAULT).use, Plugins(settings).get("sandbox", DEFAULT)
    if provider.mounts and not provider.saves:
        found.append(f"{use} cannot save a sandbox, so when that of an item is lost, all its work is made again")
    known = Record(out).state().items if out else {}
    expired = {id: known[id].kept.expired(time.time()) for id in items if id in known}
    if gone := [id for id, calls in expired.items() if calls]:
        whose = f"{', '.join(gone[:5])}{f' and {len(gone) - 5} more' if gone[5:] else ''}"
        found.append(
            f"{use} kept the files of {whose} for {KEPT_S // 86400} days, and that is over; so up to "
            f"{sum(expired.values())} finished calls and replies are made again, and paid for again"
        )
    return found


def _names_in(source: Path) -> list[tuple[str, str]]:
    """The agents and LLMs that a file makes, as far as their names are written there."""
    found: dict[tuple[str, str], None] = {}
    for node in ast.walk(ast.parse(source.read_bytes())):
        match node:
            case ast.Call(
                func=ast.Name(id=("Agent" | "LLM") as kind) | ast.Attribute(attr=("Agent" | "LLM") as kind),
                args=[ast.Constant(value=str(name)), *_],
            ):
                found[kind.lower(), name] = None
    return [*found]
