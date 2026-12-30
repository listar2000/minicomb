"""What tokens cost by public prices, for a service that does not say it.

The prices are those of genai-prices, a package that knows how each company writes the names of its models. It raises an
error for a name that it does not know, and never takes another model's price.
"""

from __future__ import annotations

import re

from minicomb.protocols import Usage

_THINKING = re.compile(r"(\(.*\)|\[.*\]|-(minimal|low|medium|high|xhigh))$")
"""What some services add to the ID of a model to say how it is asked, as in `gemini-4-neon-high`. It changes how many
tokens the model writes, and not their price. `-max` is missing, because other models have it in their own name."""

_SHORT = 1_000_000
"""A sum is priced as if each of its requests were this many times smaller, so that none counts as a long one."""


def price_of(usage: Usage, model: str, service: str = "") -> float | None:
    """What `usage` costs, or None without a public price. `service` is what `ProviderSettings.service` says, because
    Amazon has its own names and prices."""
    # Most runs never need it, and it takes a fifth of a second.
    from genai_prices import Usage as Tokens
    from genai_prices import calc_price

    if not (usage.input_tokens or usage.output_tokens):
        return None  # Nobody knows the tokens either.
    part = _SHORT if usage.is_sum else 1
    tokens = Tokens(
        input_tokens=usage.input_tokens / part,
        output_tokens=usage.output_tokens / part,
        cache_read_tokens=usage.cache_read_tokens / part,
        cache_write_tokens=usage.cache_write_tokens / part,
    )
    for name in [model] if service == "bedrock" else _names(model):
        try:
            price = calc_price(tokens, model_ref=name, provider_id="aws" if service == "bedrock" else None)
        except (LookupError, ValueError):  # The second is for numbers that cannot be, such as more cached than given.
            continue
        return float(price.total_price) * part
    return None


def _names(model: str) -> list[str]:
    """The ID, and what is left of it without the company in front and without what `_THINKING` finds."""
    names = [model, model.rpartition("/")[2]]
    return list(dict.fromkeys([*names, *(_THINKING.sub("", name) for name in names)]))
