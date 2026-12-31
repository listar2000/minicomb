"""A run, an item and an attempt as JSON values, for a program that asks for `--json`. They have the fields of the
classes that the pages are drawn from, whose docstrings explain them, and no text is cut to fit a screen."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, fields, is_dataclass
from pathlib import Path
from typing import Any

from minicomb.cli.output import Phase, asked_for, kept_of, last_command, to_resume
from minicomb.cli.text import MARKS
from minicomb.engine.events import ItemState, RunState
from minicomb.engine.parts import Part, Parts, spent_by_agent
from minicomb.engine.record import Record
from minicomb.engine.shortfall import Shortfall
from minicomb.engine.stages import Stage, Stages


def run_data(record: Record, phase: Phase, state: RunState, stages: Stages, now: float) -> dict[str, Any]:
    left = phase != "live" and any(state.items[id].status in ("waiting", "failed") for id in asked_for(state))
    return {
        "record": _plain(record.path),
        "phase": phase,
        "pipeline": state.pipeline,
        "only": state.only,
        "started_at": _plain(state.started_at),
        "models": state.models,
        "without_price": state.without_price,
        "seconds": _plain(state.seconds(now)),
        **_plain(state.spent),
        "counts": {status: state.count(status) for status in MARKS},
        "stages": [_stage(stage, now) for stage in stages.read(state.items).values()],
        "resume": to_resume(record, state) if left and last_command(record, state) else None,
        "sandboxes_left": {} if phase == "live" else _left_behind(state),
        "items": [item_data(record, item, now) for item in state.items.values()],
    }


def _left_behind(state: RunState) -> dict[str, dict[str, str]]:
    return {id: {each: machine.use for each, machine in some.items()} for id, some in state.machines.items()}


def item_data(record: Record, item: ItemState, now: float) -> dict[str, Any]:
    more = {"seconds": item.seconds(now), "folders": record.folders(item.id)}
    return _plain(item) | _plain(more) | {"returned": item.ended.get("value")}


def history_data(record: Record, item: ItemState, history: Parts, now: float) -> dict[str, Any]:
    """An item with all that happened to it."""
    more = {
        "spent_by": spent_by_agent(history.parts),
        "put_back": history.put_back,
        "history": history.parts,
        "versions": history.versions,
    }
    return item_data(record, item, now) | _plain(more)


def attempt_data(record: Record, history: Parts, part: Part) -> dict[str, Any]:
    """An attempt with all that its agents did."""
    kept: dict[str, list[Path]] = {"messages": [], "sessions": [], "service": []}
    for name, path in kept_of(record, history, part):
        kept[name].append(path)
    return {"item": history.id, **_plain(part), "kept": _plain(kept)}


def _stage(stage: Stage, now: float) -> dict[str, Any]:
    def to(stages: Mapping[tuple[str, str], int]) -> list[dict[str, Any]]:
        return [{"step": step, "agent": agent, "times": times} for (step, agent), times in stages.items()]

    more = {"median_seconds": stage.median_s(now), "attempts": stage.attempts, "sent_back_by": stage.found}
    return _plain(stage) | _plain(more) | {"then": to(stage.then), "back": to(stage.back)}


_LEFT_OUT = ("parts", "ended", "kept", "queued_by")
"""What a stage has of its items, which is in their history, and what an item has for the next run."""


def _plain(value: Any, name: str = "") -> Any:
    """A value of the field `name` in what JSON has."""
    if name == "part" and isinstance(value, Part):  # A version names only its row on the page.
        return value.number
    if name == "problems" and isinstance(value, list | tuple):
        return [asdict(short) if (short := Shortfall.read(problem)) else {"why": problem} for problem in value]
    if is_dataclass(value) and not isinstance(value, type):
        shown = {f.name: getattr(value, f.name) for f in fields(value) if f.name not in _LEFT_OUT and f.name[0] != "_"}
        return _plain(shown | ({"status": value.status} if isinstance(value, Part) else {}))
    if isinstance(value, Mapping):
        return {str(key): _plain(each, key) for key, each in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(each) for each in value]
    if isinstance(value, Path):
        return str(value.absolute())
    return round(value, 6) if isinstance(value, float) else value
