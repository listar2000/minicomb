"""Steps: the async functions a pipeline is made of."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any, overload

from minicomb.workspace import Workspace

type StepFunction = Callable[..., Awaitable[Any]]


class Step:
    """An async function over a workspace. Calling it runs it within the current run.

    A call checks `needs`, runs the function on a private copy of the workspace, checks `makes`, and then swaps the
    copy in. If anything raises, the workspace stays as it was. A missing file rejects the item. Calls still running
    inside the step when it ends are cancelled.
    """

    name: str
    needs: tuple[str, ...]
    makes: tuple[str, ...]

    def __init__(self, function: StepFunction, *, needs: tuple[str, ...], makes: tuple[str, ...]) -> None:
        raise NotImplementedError

    async def __call__(self, ws: Workspace, *args: Any, **kwargs: Any) -> Any:
        """Run the step and return what the function returns.

        Raise `MinicombError` outside a run, `WorkspaceBusy` when another call is changing `ws`, and `TypeError` for an
        argument or a value of a type that minicomb cannot save. docs/pipelines.md lists those it can.
        """
        raise NotImplementedError


@overload
def step(function: StepFunction, /) -> Step: ...
@overload
def step(*, needs: str | Sequence[str] = (), makes: str | Sequence[str] = ()) -> Callable[[StepFunction], Step]: ...
def step(function=None, /, *, needs=(), makes=()):
    """Turn an async function into a `Step`. `needs` and `makes` are patterns that must match before and after."""
    raise NotImplementedError
