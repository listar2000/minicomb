"""Waiting for work that a cancellation may not cut in two, and for work in threads."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial
from typing import Any, Protocol


class Repeat(Protocol):
    """Awaits `operation()`, and does it again after a `TransientError`. After the last try, it raises that error."""

    async def __call__[T](self, operation: Callable[[], Awaitable[T]]) -> T: ...


async def in_thread[**P, T](work: Callable[P, T], *arguments: P.args, **named: P.kwargs) -> T:
    """Do work on files in a thread, so that it does not hold up the event loop. A thread cannot be stopped, so a
    cancellation comes through when the work is done.

    The threads are shared, so `work` may not wait for anything that needs one of them. `in_own_thread` is for that."""
    return await to_the_end(asyncio.to_thread(work, *arguments, **named))


async def in_own_thread[**P, T](work: Callable[P, T], *arguments: P.args, **named: P.kwargs) -> T:
    """Do work in a new thread, such as the code of a pipeline, which waits there for files that `in_thread` reads.

    A cancellation comes through at once, because `work` may hang. The thread then goes on for nothing, so `work` may
    change only what nobody uses afterwards."""
    thread = ThreadPoolExecutor(1)
    try:
        call = partial(copy_context().run, work, *arguments, **named)
        return await asyncio.get_running_loop().run_in_executor(thread, call)
    finally:
        thread.shutdown(wait=False)


async def to_the_end[T](work: Coroutine[Any, Any, T]) -> T:
    """Await `work` to its end, however often this is cancelled meanwhile, and only then raise the cancellation.

    Use it for what may not stay half done, such as swapping files or stopping a sandbox. The end of a call does not
    stop `work` either, so give it a limit of its own if it could hang.
    """
    task = asyncio.create_task(work)  # No call knows this task, so none cancels it.
    cancelled = None
    while not task.done():
        try:
            await asyncio.wait([task])
        except asyncio.CancelledError as error:
            cancelled = error
    if cancelled:
        raise cancelled from task.exception()
    return task.result()
