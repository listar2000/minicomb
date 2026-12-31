"""Groups of checks for Harbor tasks."""

from collections.abc import Sequence

from minicomb import Check
from minicomb.harbor import noop_fails, oracle_passes, solution_fails, valid

__all__ = ["proven"]


def proven(task: str = ".", *, wrong: str | Sequence[str] = ()) -> list[Check | tuple[Check, ...]]:
    """Return checks for the task in `task`. After `valid` passes, the solution trials run at the same time.

    The task's solution has to pass. Doing nothing and each solution in `wrong` have to fail. Give one name or
    several, each a script or a solution folder relative to the workspace. Missing files raise no error here.
    The checks report problems when you pass the list to `verify` or `until`.
    """
    names = (wrong,) if isinstance(wrong, str) else wrong
    return [
        valid.at(task),
        (oracle_passes.at(task), noop_fails.at(task), *(solution_fails(name, task=task) for name in names)),
    ]
