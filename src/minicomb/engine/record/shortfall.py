"""A criterion that lacks points, as text and in its parts.

A rubric writes the text for the agent that has to improve the files. The record keeps only the text, so the command
line reads the parts back, to show the judge's finding before the criterion that it is about.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_TEXT = re.compile(
    r"(?P<criterion>.+?): (?P<points>\d+) of (?P<of>\d+) points"
    r'(?:, and it needs (?P<needs>\d+),|(?P<enough>, which is enough,))? for "(?P<asks>.*?)" (?P<why>.*)',
    re.DOTALL,
)
_QUOTES = " The judge quotes "


@dataclass(frozen=True)
class Shortfall:
    criterion: str
    """Its name. A rubric for a subfolder puts that before it, as in `task: clear`."""
    points: int
    of: int
    asks: str
    """What the criterion says."""
    why: str
    """The judge's reason."""
    quotes: str = ""
    """The passages that the judge means, each after its file."""
    needs: int | None = None
    """The points that this criterion needs, if that is some but not all of them."""
    enough: bool = False
    """Whether the rubric needs no more points from it, so that it does not fail for this criterion."""

    def __str__(self) -> str:
        needs = ", which is enough," if self.enough else f", and it needs {self.needs}," if self.needs else ""
        asks = self.asks.replace('"', "'")  # `read` takes the next double quote for the end.
        return (
            f'{self.criterion}: {self.points} of {self.of} points{needs} for "{asks}" {self.why}'
            f"{_QUOTES + self.quotes if self.quotes else ''}"
        )

    @classmethod
    def read(cls, problem: str) -> Shortfall | None:
        """The parts of a problem, or None if no rubric wrote it."""
        found = _TEXT.fullmatch(problem)
        if not found:
            return None
        why, _, quotes = found["why"].partition(_QUOTES)
        return cls(
            criterion=found["criterion"],
            points=int(found["points"]),
            of=int(found["of"]),
            asks=found["asks"],
            why=why,
            quotes=quotes,
            needs=int(found["needs"]) if found["needs"] else None,
            enough=bool(found["enough"]),
        )
