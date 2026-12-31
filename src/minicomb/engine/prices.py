"""What a request cost when its service does not say it: the public price of its tokens, or as much more or less as the
provider asked for other requests to the model.

The public prices are those of genai-prices, a package that knows how each company writes the names of its models. It
finds some by how a name begins, and then `claude-opus-5.5-batch` would get the price of `claude-opus-5.5`. So a price
counts only if the package lists the model by exactly that name, or if the two names mean the same.
"""

from __future__ import annotations

import re
from collections import defaultdict
from contextlib import suppress
from dataclasses import replace
from typing import TYPE_CHECKING

from minicomb.protocols import Usage

if TYPE_CHECKING:
    from genai_prices.types import MatchLogic

_THINKING = re.compile(r"(\(.*\)|\[.*\]|@default|-(minimal|low|medium|high|xhigh))$")
"""What some services add to the ID of a model to say how it is asked, as in `gemini-4-neon-high`. It changes how many
tokens the model writes, and not their price. Google has `@default` behind the models of other companies. `-max` is
missing, because other models have it in their own name."""

_SHORT = 1_000_000
"""A sum is priced as if each of its requests were this many times smaller, so that none counts as a long one."""


_REGION = re.compile(r"^(regional|global|us|us-gov|eu|apac|au|ca|jp|in)\.")
_VERSION = re.compile(r"-v?\d+:\d+$|-v\d+$")
"""What Amazon puts around the name of a model."""
_SAME = re.compile(r"(-(\d{4}|\d{8}|\d{4}-\d\d-\d\d|latest|preview|instruct))+$")
"""What a model may or may not have at the end of its name, such as a date."""


class Prices:
    """What each provider asked in a run, beside the public prices of the same requests."""

    def __init__(self) -> None:
        # Sums of the cost, the public price and the cached tokens, for requests with mostly new input and the others.
        self._asked = defaultdict[tuple[str, str], tuple[list[float], list[float]]](lambda: ([0, 0, 0], [0, 0, 0]))

    def settled(self, usage: Usage, model: str, provider: str = "", service: str = "") -> Usage:
        """`usage` with an estimate if nobody said what it cost. `service` is as in `price_of`."""
        public, cached = price_of(usage, model, service), usage.cache_read_tokens
        new, others = self._asked[provider, model]
        if usage.cost_usd is None and public is not None:
            times, more = new[0] / new[1] if new[1] else 1, 0.0
            if new[1] and others[2]:  # Companies differ most in what they ask for a cached token.
                more = (others[0] - times * others[1]) / others[2]
            return replace(usage, cost_usd=max(times * public + more * cached, 0), is_estimate=True)
        if provider and usage.cost_usd and public and not usage.is_estimate:
            sums = new if 2 * cached < usage.input_tokens else others
            sums[:] = sums[0] + usage.cost_usd, sums[1] + public, sums[2] + cached
        return usage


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
