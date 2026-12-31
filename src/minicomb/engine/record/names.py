"""The names of runs and items: drawing new ones, and finding what has one.

A name is that of a folder, `records/runs/<run>` or `records/runs/<run>/<item>`. All of them are one pool, so a name
means one thing in a folder of records.
"""

from __future__ import annotations

import json
import os
import random
import shlex
from pathlib import Path

import coolname

from minicomb.engine.record.inputs import STARTED_AT
from minicomb.errors import SettingsError, closest

RECORDS = Path("records")
"""Where the records are, unless someone names another folder with `--records`."""
RUNS, INPUT_FILE = "runs", "input.json"
"""The folder in it that has the runs, and the file in the folder of a run that says what it started from, and when."""
STARTING = ".minicomb-start-"
"""Begins the name of the folder of a run that is not there yet. Its own name follows."""

# The other words of the package are fine as the name of a folder that someone passes on.
_LEFT_OUT = {"aboriginal", "booby", "chubby", "cocky", "demonic", "fat", "gay", "girlish", "hairy", "illegal"}
_LEFT_OUT |= {"kickass", "killer", "mongrel", "naked", "polynesian", "sexy", "skinny"}

# Of our own, because a pipeline may set the seed of Python's, or rely on what that draws.
coolname.replace_random(random.Random())


def draw() -> str:
    """A name of three words, such as `happy-winter-horse`. It may be taken."""
    while True:
        words = coolname.generate(3)
        if len(words) == 3 and _LEFT_OUT.isdisjoint(words):  # One in three has four, such as `kiwi-of-great-joy`.
            return "-".join(words)


def new_names(runs: Path, count: int) -> list[str]:
    """So many names that nothing in the folder `runs` has, not even a run that is being made."""
    taken = set[str]()
    for run in _folders(runs):
        taken |= {run.name.removeprefix(STARTING), *(item.name for item in _folders(run))}
    names: dict[str, None] = {}
    while len(names) < count:
        if (name := draw()) not in taken:
            names[name] = None
    return [*names]


def find(records: Path, name: str | None = None) -> tuple[Path, str | None]:
    """The folder of the run that `name` means, and the item, or None if it means the run itself. It is a whole name, or
    a beginning that only one name has. Without a name, it is the run that was started last.

    Raise `SettingsError` if nothing or more than one thing has it, or if several runs were started last."""
    runs = _runs(records)
    if name is None:
        started = when_started(records)
        if not started:
            raise SettingsError(f"there is no run in {records}")
        if unknown := [run for run, at in started.items() if at is None]:
            told = f"{unknown[0] / INPUT_FILE} does not say when the run was started; name the run that you mean"
            raise SettingsError(told)
        latest = max(at or 0 for at in started.values())
        last = sorted(run for run, at in started.items() if at == latest)
        if len(last) > 1:  # Such as a run and a copy of it.
            told = " and ".join(run.name for run in last)
            raise SettingsError(f"{told} were started at the same time; name the one that you mean")
        return last[0], None

    known = [(run.name, run, None) for run in runs]
    known += [(item.name, run, item.name) for run in runs for item in _folders(run) if item.name[0] != "."]
    found = [each for each in known if each[0] == name] or [each for each in known if name and each[0].startswith(name)]
    if not found:
        meant = closest(name, [each for each, _, _ in known]) if name else None
        near = f'; did you mean "{meant}"?' if meant else f" in {records}"
        raise SettingsError(f'there is no run or item "{name}"{near}')
    if len(found) > 1:
        # Only somebody who copied a run by hand has a name twice.
        twice = len({each for each, _, _ in found}) < len(found)
        fits = sorted(f"{run.name}/{item}" if twice and item else each for each, run, item in found)
        told = [*fits[:9], f"{len(fits) - 9} more"] if len(fits) > 10 else fits
        raise SettingsError(f'"{name}" fits {", ".join(told[:-1])} and {told[-1]}')
    return found[0][1:]


def when_started(records: Path) -> dict[Path, float | None]:
    """The folder of each run, and when that was started, or None if it does not say so."""
    return {run: _started_at(run) for run in _runs(records) if (run / INPUT_FILE).exists()}


def _runs(records: Path) -> list[Path]:
    return [run for run in _folders((records / RUNS).absolute()) if run.name[0] != "."]


def _started_at(run: Path) -> float | None:
    """Not the time of the file, which a copy of the run would not keep."""
    try:
        return float(json.loads((run / INPUT_FILE).read_bytes())[STARTED_AT])
    except (ValueError, TypeError, KeyError):
        return None


def to_paste(does: str, run: Path, *arguments: str) -> str:
    """`minicomb DOES` with these arguments, for something in the folder of a run, so that it works when pasted here."""
    records, here = run.absolute().parents[1], Path.cwd()
    folder = str(records.relative_to(here) if records.is_relative_to(here) else records)
    where = [] if records == here / RECORDS else ["--records", f"./{folder}" if folder[0] == "-" else folder]
    return shlex.join(["minicomb", does, *arguments, *where])


def _folders(folder: Path) -> list[Path]:
    """Those in it, or none if it is gone."""
    try:
        with os.scandir(folder) as entries:
            return [Path(entry) for entry in entries if entry.is_dir()]
    except FileNotFoundError:
        return []
