"""What tokens cost: what the service says when asked, or else by public prices.

The prices are those of genai-prices, a package that knows how each company writes the names of its models. It finds
some by how a name begins, and then `claude-opus-5.5-batch` would get the price of `claude-opus-5.5`. So a price counts
only if the package lists the model by exactly that name, or if the two names mean the same.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Collection
from contextlib import suppress
from typing import TYPE_CHECKING

import httpx

from minicomb.protocols import Usage

if TYPE_CHECKING:
    from genai_prices.types import MatchLogic

_THINKING = re.compile(r"(\(.*\)|\[.*\]|@default|-(minimal|low|medium|high|xhigh))$")
"""What some services add to the ID of a model to say how it is asked, as in `gemini-4-neon-high`. It changes how many
tokens the model writes, and not their price. Google has `@default` behind the models of other companies. `-max` is
missing, because other models have it in their own name."""

_SHORT = 1_000_000
"""A sum is priced as if each of its requests were this many times smaller, so that none counts as a long one."""

_AGAIN_S, _ENOUGH_S = 3, 30
"""When to ask again what an answer cost, and when to stop. Vercel and OpenRouter know it 12 seconds after its end."""

_REGION = re.compile(r"^(regional|global|us|us-gov|eu|apac|au|ca|jp|in)\.")
_VERSION = re.compile(r"-v?\d+:\d+$|-v\d+$")
"""What Amazon puts around the name of a model."""
_SAME = re.compile(r"(-(\d{4}|\d{8}|\d{4}-\d\d-\d\d|latest|preview|instruct))+$")
"""What a model may or may not have at the end of its name, such as a date."""


async def charged(answers: Collection[str], url: str, key: str | None) -> float | None:
    """What a service took for all `answers`, which are IDs, or None if it does not say it for each in time. `url` is
    what `ProviderSettings.costs_url` says."""

    async def one(answer: str) -> float:
        while True:
            with suppress(httpx.HTTPError, ValueError, LookupError, TypeError):
                found = await client.get(url, params={"id": answer})
                return float(found.raise_for_status().json()["data"]["total_cost"])
            await asyncio.sleep(_AGAIN_S)

    with suppress(TimeoutError):
        async with asyncio.timeout(_ENOUGH_S), httpx.AsyncClient(headers={"Authorization": f"Bearer {key}"}) as client:
            return sum(await asyncio.gather(*map(one, answers)))
    return None


def price_of(usage: Usage, model: str, service: str = "") -> float | None:
    """What `usage` costs, or None without a public price. `service` is what `ProviderSettings.service` says, because
    Amazon has its own names and prices."""
    # Most runs never need it, and it takes a fifth of a second.
    from genai_prices import Usage as Tokens
    from genai_prices import calc_price

    counts = (usage.input_tokens, usage.output_tokens, usage.cache_read_tokens, usage.cache_write_tokens)
    if not any(counts[:2]) or min(counts) < 0:
        return None  # Nobody knows the tokens either.
    part = _SHORT if usage.is_sum else 1
    cached = usage.cache_read_tokens + usage.cache_write_tokens
    apart = cached if cached > usage.input_tokens else 0  # Then the service counts them beside the input.
    tokens = Tokens(
        input_tokens=(usage.input_tokens + apart) / part,
        output_tokens=usage.output_tokens / part,
        cache_read_tokens=usage.cache_read_tokens / part,
        cache_write_tokens=usage.cache_write_tokens / part,
    )
    is_amazon = service == "bedrock"
    for name in [model] if is_amazon else _names(model):
        with suppress(LookupError):
            price = calc_price(tokens, model_ref=name, provider_id="aws" if is_amazon else None)
            if _lists(price.model.match, name) or _plain(name, is_amazon) == _plain(price.model.id, is_amazon):
                return float(price.total_price) * part
    return None


def _lists(clause: MatchLogic, name: str) -> bool:
    """Whether the package has this very name for the model, as it has `gpt-5.2-codex` for `gpt-5.2`."""
    from genai_prices.types import ClauseEquals, ClauseOr

    match clause:
        case ClauseOr(or_=clauses):
            return any(_lists(one, name) for one in clauses)
        case ClauseEquals(equals=known):
            return known.lower() == name.lower()
    return False


def _plain(name: str, is_amazon: bool) -> str:
    """The name without what may differ although the model is the same."""
    name = name.lower()
    if is_amazon:
        name = _VERSION.sub("", _REGION.sub("", name))
    return _SAME.sub("", re.sub(r"[._@]", "-", name))


def _names(model: str) -> list[str]:
    """The ID, and what is left of it without the company in front and without what `_THINKING` finds.

    With a `~`, as in `~google/gemini-flash-latest`, OpenRouter chooses the model. What is left may then name another
    model of the company.
    """
    names = [model] if "~" in model else [model, model.rpartition("/")[2]]
    return list(dict.fromkeys([*names, *(_THINKING.sub("", name) for name in names)]))
