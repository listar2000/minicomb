"""A run, an item and an attempt as JSON values, for a program that asks for `--json`. They say what the pages say, and
no text is cut to fit a screen."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from minicomb.cli.output import Phase, asked_for, count_left, kept_of, last_attempt, to_resume
from minicomb.cli.text import MARKS, reason_of
from minicomb.engine.events import ItemState, RunState
from minicomb.engine.history import Part, Spent, Turn, spent_by_agent
from minicomb.engine.record import Record
from minicomb.engine.shortfall import Shortfall
from minicomb.engine.stages import Stage, Stages


def run_data(record: Record, phase: Phase, state: RunState, stages: Stages, now: float) -> dict[str, Any]:
    status = "running" if phase == "live" else "stopped" if phase == "ended" and count_left(state) else phase
    left = phase != "live" and any(state.items[id].status in ("waiting", "failed") for id in asked_for(state))
    last = state.last_run(now)
    return {
        "record": str(record.path.absolute()),
        "pipeline": state.pipeline,
        "status": status,
        "started_at": _iso(state.started_at),
        "ended_at": _iso(state.ended_at),
        "seconds": round(state.seconds(now), 1),
        **_spent(state),
        "models": state.models,
        "last_run": None if last is None else _run_alone(*last),
        "changed": state.plan.changed,
        "counts": {status: state.count(status) for status in MARKS},
        "stages": [_stage(stage, now) for stage in stages.read(state.items).values()],
        "resume": to_resume(record, state) if left and record.command else None,
        "items": [item_data(record, item, now) for item in state.items.values()],
    }


def item_data(record: Record, item: ItemState, now: float) -> dict[str, Any]:
    folder, results = record.path.absolute() / "items" / item.id, record.path.absolute() / "results" / item.id
    place = item.cut_off or item.place
    data: dict[str, Any] = {
        "id": item.id,
        "status": item.status,
        "reason": reason_of(item) or None,
        "problems": [_problem(problem) for problem in item.problems],
        "checks": [_check(result) for result in item.checks],
        "attempts_used": item.attempts_used,
        "returned": record.value(item.id),
        "started_at": _iso(item.started_at),
        "ended_at": _iso(item.ended_at),
        "seconds": round(item.seconds(now), 1),
        **_spent(item),
        "files": str(folder / "workspace"),
        "results": str(results) if item.status == "done" and results.exists() else None,
    }
    if item.status == "running" or item.cut_off:
        data["at"] = {
            "step": place.step or None,
            "agent": place.agent or None,
            "attempt": place.attempt or None,
            "attempts": place.attempts or None,
        }
        data["checking"] = place.checking
    if item.status == "running":
        data |= {"doing": item.text.strip().rpartition("\n")[2] or None}
        data["retrying"] = item.retrying
        data["trials"] = {"ended": item.trials_ended, "trials": item.trials} if item.trials else None
        data["quiet_seconds"] = None if item.waits_for_trials else round(now - (item.last_at or now), 1)
    return data


def history_data(record: Record, item: ItemState, parts: Sequence[Part], now: float) -> dict[str, Any]:
    """An item with all that happened to it."""
    left = last_attempt(record, item)
    return {
        **item_data(record, item, now),
        "last_attempt": str(left.absolute()) if left else None,
        "spent_by": {agent: _spent(spent) for agent, spent in spent_by_agent(parts).items()},
        "history": [part_data(part, now) for part in parts],
    }


def attempt_data(record: Record, id: str, part: Part, parts: Sequence[Part], now: float) -> dict[str, Any]:
    """An attempt with all that its agents did."""
    kept = [(name, str(path.absolute())) for name, path in kept_of(record, id, part, parts)]
    return {
        "item": id,
        **part_data(part, now),
        "turns": [_turn(turn, now) for turn in part.turns],
        "files": next((path for name, path in kept if name == "files"), None),
        "messages": [path for name, path in kept if name == "messages"],
        "sessions": [path for name, path in kept if name == "sessions"],
        "trial_folders": [path for name, path in kept if name == "trials"],
    }


def part_data(part: Part, now: float) -> dict[str, Any]:
    return {
        "number": part.number or None,
        "run": part.run,
        "step": part.step,
        "agent": part.agent or None,
        "attempt": part.attempt or None,
        "attempts": part.attempts or None,
        "status": part.status,
        "error": part.error,
        "started_at": _iso(part.started_at),
        "seconds": round((part.ended_at or now) - part.started_at, 1),
        **_spent(part),
        "trials": next((turn.trials for turn in part.turns if turn.trials), None),
        "problems": [_problem(problem) for problem in part.problems],
        "checks": [_check(result) for result in part.results],
    }


def _turn(turn: Turn, now: float) -> dict[str, Any]:
    return {
        "agent": turn.agent,
        "model": turn.model or None,
        "started_at": _iso(turn.started_at),
        "seconds": round((turn.ended_at or now) - turn.started_at, 1),
        **_spent(turn),
        "trials": turn.trials,
        "error": turn.error,
        "did": [{did.kind: did.text, "after": round(did.at - turn.started_at, 1)} for did in turn.did],
    }


def _stage(stage: Stage, now: float) -> dict[str, Any]:
    return {
        "step": stage.step or None,
        "agent": stage.agent or None,
        "items": [{"id": id, "status": status} for id, status in stage.items.items()],
        "median_seconds": round(stage.median_s(now), 1),
        **_spent(stage),
        "attempts": stage.attempts,
        "sent_back": len(stage.sent_back),
        "sent_back_by": stage.found,
        "then": [{"step": step or None, "agent": agent or None, "items": n} for (step, agent), n in stage.then.items()],
        "back": [{"step": step or None, "agent": agent or None, "times": n} for (step, agent), n in stage.back.items()],
    }


def _iso(at: float | None) -> str | None:
    return datetime.fromtimestamp(at, UTC).isoformat(timespec="seconds") if at else None


def _run_alone(seconds: float, cost_usd: float, some_cost_unknown: bool) -> dict[str, Any]:
    return {
        "seconds": round(seconds, 1),
        "cost_usd": round(cost_usd, 6),
        "some_cost_unknown": some_cost_unknown,
    }


def _spent(spent: RunState | ItemState | Spent) -> dict[str, Any]:
    return {
        "tokens": spent.tokens,
        "cost_usd": round(spent.cost_usd, 6),
        "some_cost_unknown": spent.some_cost_unknown,
    }


def _check(result: Mapping[str, Any]) -> dict[str, Any]:
    return {**result, "problems": [_problem(problem) for problem in result["problems"]]}


def _problem(problem: str) -> dict[str, Any]:
    """What was found, and for a criterion of a rubric what that is about."""
    short = Shortfall.read(problem)
    if short is None:
        return {"found": problem}
    parts = dataclasses.asdict(short)
    return {"found": parts.pop("why"), **parts}
