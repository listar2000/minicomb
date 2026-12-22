"""Rubrics: criteria that a model judges."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from minicomb.agent import LLM, Agent
from minicomb.checks import CheckResult
from minicomb.workspace import Workspace


class Rubric:
    """Named criteria judged by an agent or an LLM. It is used wherever a check is.

    The judge gives each criterion 0 to `points` points, says why, and quotes files as evidence. The rubric passes
    when every criterion reaches `minimum_each` and the sum reaches `minimum_total`. Without either, every
    criterion needs full points. When it fails, each criterion below full points is a problem.

    The judge answers with one JSON object, its verdict:

        {"<criterion>": {"points": 2, "why": "...", "quotes": [{"file": "page.md", "text": "..."}]}, ...}

    A quote has to appear in the file it names, ignoring differences in white space, and a criterion with points
    needs one. A verdict that breaks these rules goes back to the judge up to three times. After that, a wrong quote is
    ignored if its criterion has a right one, and anything else raises `MinicombError`: a judge that cannot be trusted
    is not a problem with the files.

    Each judgement uses a new chat. An agent reads a copy of the files in its sandbox. An LLM gets the files in its
    message, so they must be text and at most 256 KiB in all. Otherwise the item fails, and the reason names the file
    that does not fit. `reading` limits which files the judge gets, and a pattern in it that matches nothing is a
    problem.
    """

    name: str

    def __init__(
        self,
        judge: Agent | LLM,
        criteria: Mapping[str, str],
        *,
        name: str = "rubric",
        instruction: str = "",
        points: int = 1,
        minimum_each: int | None = None,
        minimum_total: int | None = None,
        reading: str | Sequence[str] = (),
    ) -> None:
        """Raise `ValueError` for no criteria, or for a minimum that is negative or cannot be reached."""
        raise NotImplementedError

    async def judge(self, ws: Workspace) -> CheckResult:
        raise NotImplementedError

    def at(self, folder: str) -> Rubric:
        raise NotImplementedError
