"""Steps: the async functions a pipeline is made of."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from functools import partial, update_wrapper
from typing import Any, overload

from minicomb.engine.files.line import missing
from minicomb.engine.record.inputs import Needs
from minicomb.engine.run.call import current_call
from minicomb.engine.run.codec import source_of
from minicomb.errors import FileProblem, Reject
from minicomb.patterns import Patterns, checked
from minicomb.workspace import Workspace, all_awaited, awaited

type StepFunction = Callable[..., Awaitable[Any]]


class Step:
    """An async function over a workspace. Calling it runs it within the current run.

    The function works on a private copy of the workspace. When it has returned, what it changed and `writes` covers
    lands on the workspace, and other files that it made end with the step. If anything raises, the workspace stays as
    it was. Each plain name in `writes` has to exist then, or the item is rejected. Calls still running inside the step
    when it ends are cancelled.
    """

    name: str
    writes: Patterns
    input: str | None
    """Where the file or folder of an item goes when this step is the pipeline. With None, that is `input/`."""

    def __init__(self, function: StepFunction, *, writes: Patterns, input: str | None = None) -> None:
        name = getattr(function, "__name__", None)
        # A later run would not notice that the arguments in a `partial` changed.
        if name is None or isinstance(function, partial) or not inspect.iscoroutinefunction(function):
            raise TypeError(
                f"a step has to be a function made with `async def`, and {function} is not. To set some of its "
                "arguments, pass them when you call the step."
            )
        update_wrapper(self, function)
        self.name = name
        self.writes = writes
        self.input = input
        self._function = function
        self._source = source_of(function)

    @awaited
    async def __call__(self, ws: Workspace, *args: Any, **kwargs: Any) -> Any:
        """Run the step and return what the function returns.

        Raise `MinicombError` outside a run, `WorkspaceBusy` when a call that runs may write the same files, and
        `TypeError` for an argument or a value of a type that minicomb cannot save. `step` lists what it can.
        """
        # Nothing may be awaited before `make`, so that calls of one `gather` start from the same files.
        given = self._arguments(ws, *args, **kwargs)
        arguments = {"source": self._source, "writes": self.writes, "arguments": given}

        async def work(mine: Workspace, _: object) -> Any:
            with all_awaited():
                value = await self._function(mine, *args, **kwargs)
            await call.end_inner()  # From here on, nothing may write there.
            if absent := await missing(mine, self.writes, onto=ws):
                raise FileProblem(f"{self.name} did not write {', '.join(absent)}")
            call.check_value(value)
            return value

        call = current_call().open(self.name, is_step=True)
        call.given = given
        call.publish("step_started")
        outcome = "failed"
        try:
            value = await call.make(
                ws,
                arguments,
                work,
                sees=[None],
                writes=[self.writes],
                only=self.writes,
                reuse=lambda _: "always",
            )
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
        (name, value), *others = bound.arguments.items()
        if bound.signature.parameters[name].kind is inspect.Parameter.VAR_POSITIONAL:
            others.append((name, value[1:]))
        return dict(others)


def needs_of(pipeline: Step) -> Needs:
    """What a pipeline needs of each item."""
    arguments = [*inspect.signature(pipeline._function).parameters.values()][1:]
    defaults = {each.name: each.default for each in arguments}
    if "prompt" not in defaults:
        return Needs(pipeline.name, "refused", pipeline.input)
    is_needed = defaults["prompt"] is inspect.Parameter.empty
    return Needs(pipeline.name, "needed" if is_needed else "optional", pipeline.input)


@overload
def step(function: StepFunction, /) -> Step: ...
@overload
def step(*, writes: str | Sequence[str] | None = None, input: str | None = None) -> Callable[[StepFunction], Step]: ...
def step(function=None, /, *, writes=None, input=None):
    """Turn an async function into a `Step`. `writes` are patterns for what the step delivers. Without them, that is
    everything, and with `writes=()` nothing, which suits a step that only judges. Each plain name in them
    has to exist at the end, or the item is rejected.

    Its first argument is the workspace. It can take more, and return a value. Both have to be made of JSON values,
    tuples, versions, paths, dataclasses, agents, LLMs, checks or functions, because minicomb compares and saves them. A
    workspace is none of these, so give it `fork.version`, whose `fork()` is a workspace again. The class of an object
    that it returns, or a function, has to stand at the top of a module.

    Other files that it makes are scratch, and end with it. Its own code may not change a file outside `writes` that was
    there before, which raises an error.

    `input` counts only for a pipeline. It says where the item's own file or folder is in the workspace. Each item then
    needs a folder if the name ends with a slash, as in `repo/`, and a file otherwise. `./` puts what is in the folder
    at the top of the workspace. Without `input`, an item may have either or neither, and it is in `input/`.

    Await it, as in `await page(ws, "French")`. When a run goes on, a finished step is reused as a whole if it called no
    `agent.work`, no `verify`, no service and no other step. Otherwise it runs again, and reuses those calls. So put an
    expensive question or session in a step of its own. docs/run/record.md has the rules.

    ```python
    @step(writes="page.md")
    async def page(ws, language):
        await writer.work(ws, f"Write page.md in {language}.", until=[has_title])
    ```
    """

    def make(function: StepFunction, /) -> Step:
        return Step(function, writes=checked(writes), input=_checked_place(input))

    return make(function) if function else make


def _checked_place(name: str | None) -> str | None:
    if name is None or name in (".", "./"):
        return name and "./"
    with suppress(ValueError):
        if "*" not in name and not name.startswith("!"):
            return "".join(checked(name) or ())
    # Without the name, which may hold a key. While the pipeline is imported, nobody knows the keys yet.
    raise ValueError('`input=` has to name one file or one folder of the workspace, such as "text.md" or "repo/"')
