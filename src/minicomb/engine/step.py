"""Steps: the async functions a pipeline is made of."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping, Sequence
from functools import partial, update_wrapper
from typing import Any, overload

from minicomb.engine.call import Start, current_call, in_thread
from minicomb.engine.codec import source_of
from minicomb.engine.context import changing
from minicomb.errors import FileProblem, Reject
from minicomb.workspace import Workspace, patterns_of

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
        name = getattr(function, "__name__", None)
        # A later run would not notice that the arguments in a `partial` changed.
        if name is None or isinstance(function, partial) or not inspect.iscoroutinefunction(function):
            raise TypeError(
                f"a step has to be a function made with `async def`, and {function} is not. To set some of its "
                "arguments, pass them when you call the step."
            )
        update_wrapper(self, function)
        self.name = name
        self.needs = needs
        self.makes = makes
        self._function = function
        self._source = source_of(function)

    async def __call__(self, ws: Workspace, *args: Any, **kwargs: Any) -> Any:
        """Run the step and return what the function returns.

        Raise `MinicombError` outside a run, `WorkspaceBusy` when another call is changing `ws`, and `TypeError` for an
        argument or a value of a type that minicomb cannot save. docs/pipelines.md lists those it can.
        """
        arguments = self._arguments(ws, *args, **kwargs)
        place = current_call().place_of(ws)

        async def work(_: Start | None) -> Any:
            copy = await in_thread(ws.fork)
            if place is not None:
                call.own = copy.path, place
            await in_thread(_require, copy, self.needs, f"{self.name} cannot start without")
            value = await self._function(copy, *args, **kwargs)
            await call.end_inner()  # From here on, nothing may write to the copy.
            await in_thread(_require, copy, self.makes, f"{self.name} did not make")
            call.check_value(value)
            call.made = copy
            return value

        with changing(ws):
            call = current_call().open(self.name, is_step=True)
            call.publish("step_started")
            outcome = "failed"
            try:
                value = await call.make(ws, {"source": self._source, "arguments": arguments}, work, lambda _: "always")
                if place is not None:
                    await in_thread(call.item.show, ws, place)
                outcome = "done"
                return value
            except Reject:
                outcome = "rejected"
                raise
            finally:
                call.publish("step_ended", outcome=outcome)

    def _arguments(self, *args: Any, **kwargs: Any) -> Mapping[str, Any]:
        """Every argument except the workspace, by name, with the defaults."""
        bound = inspect.signature(self._function).bind(*args, **kwargs)
        bound.apply_defaults()
        return dict(list(bound.arguments.items())[1:])


def _require(ws: Workspace, patterns: Sequence[str], message: str) -> None:
    if missing := [pattern for pattern in patterns if not ws.exists(pattern)]:
        raise FileProblem(f"{message} {', '.join(missing)}")


@overload
def step(function: StepFunction, /) -> Step: ...
@overload
def step(*, needs: str | Sequence[str] = (), makes: str | Sequence[str] = ()) -> Callable[[StepFunction], Step]: ...
def step(function=None, /, *, needs=(), makes=()):
    """Turn an async function into a `Step`. `needs` and `makes` are patterns that must match before and after."""

    def make(function: StepFunction, /) -> Step:
        return Step(function, needs=patterns_of(needs), makes=patterns_of(makes))

    return make(function) if function else make
