"""Decides whether more items may start.

When a provider answers nobody, for example because a plan is used up, each further item would cost time and money only
to fail in the same way. So no more start, those that run go on as far as they can, and the run ends. How an error reads
does not prove that, and one item may ask for something that no other does. So minicomb asks the same model for a word.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from minicomb.engine.call import Call, Life, Run
from minicomb.engine.context import model_behind, retrying
from minicomb.engine.record import ItemWriter
from minicomb.errors import TransientError
from minicomb.settings import AgentSettings, LLMSettings


class Starts:
    def __init__(self, run: Run, items: int) -> None:
        """`items` is how many are to start."""
        self._run = run
        self._left = items
        self._asked: set[tuple[str, str]] = set()
        """The providers that are being asked, each with the model."""
        self._settled = asyncio.Event()
        """Whether none is being asked, or no more items start in any case."""
        self._settled.set()
        self._over = False

    async def another(self) -> bool:
        """Whether one more item may start. While a provider is asked, wait for the answer."""
        while not self._settled.is_set():
            await self._settled.wait()
        self._left -= not self._over
        return not self._over

    async def look_into(self, error: BaseException, item: ItemWriter) -> None:
        """Find out whether what ended `item` would end every other item too. The retries show as those of the item."""
        of = model_behind(error)
        if of is None or self._over or not self._left or (of.provider, of.model) in self._asked:
            return
        self._asked.add((of.provider, of.model))
        self._settled.clear()
        try:
            says = await self._outage(of, item)
            if says and not self._over:
                self._over = True
                self._run.publish("provider_down", provider=of.provider, model=of.model, error=says)
        finally:
            self._asked.remove((of.provider, of.model))
            if self._over or not self._asked:
                self._settled.set()

    async def _outage(self, of: AgentSettings | LLMSettings, item: ItemWriter) -> str | None:
        """What the provider says if it answers nobody."""
        began = time.monotonic()

        async def ask() -> str | None:
            provider: Any = self._run.plugins.get("provider", of.provider)
            is_agent = isinstance(of, AgentSettings)
            try:  # The options of an agent are for its harness.
                return await provider.outage(of.model, {} if is_agent else of.options, from_sandbox=is_agent)
            except TransientError:
                if self._run.answered.get((of.provider, of.model), 0) > began:
                    return None  # It is slow or busy, and does answer.
                raise

        try:
            async with Call(self._run, Life(item)).running():
                return await retrying(ask)
        except TransientError as error:
            return str(error)
        except Exception:  # A provider of someone's own need not have `outage`. Nothing here may end the other items.
            return None
