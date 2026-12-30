"""What tokens cost by public prices, for a service that does not say it.

The prices are those of genai-prices, a package that knows how each company writes the names of its models. It finds
some by how a name begins, and then `claude-opus-5.5-batch` would get the price of `claude-opus-5.5`. So the name that
it found is compared with the one that was asked for.
"""

from __future__ import annotations

import re
from contextlib import suppress

from minicomb.protocols import Usage

_THINKING = re.compile(r"(\(.*\)|\[.*\]|-(minimal|low|medium|high|xhigh))$")
"""What some services add to the ID of a model to say how it is asked, as in `gemini-4-neon-high`. It changes how many
tokens the model writes, and not their price. `-max` is missing, because other models have it in their own name."""

_SHORT = 1_000_000
"""A sum is priced as if each of its requests were this many times smaller, so that none counts as a long one."""


_REGION = re.compile(r"^(regional|global|us|us-gov|eu|apac|au|ca|jp|in)\.")
_VERSION = re.compile(r"-v?\d+:\d+$|-v\d+$")
"""What Amazon puts around the name of a model."""
_SAME = re.compile(r"(-(\d{4}|\d{8}|\d{4}-\d\d-\d\d|latest|preview|instruct))+$")
"""What a model may or may not have at the end of its name, such as a date."""


def price_of(usage: Usage, model: str, service: str = "") -> float | None:
    """What `usage` costs, or None without a public price. `service` is what `ProviderSettings.service` says, because
    Amazon has its own names and prices."""
    # Most runs never need it, and it takes a fifth of a second.
    from genai_prices import Usage as Tokens
    from genai_prices import calc_price

    if not (usage.input_tokens or usage.output_tokens):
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
            if _plain(name, is_amazon) == _plain(price.model.id, is_amazon):
                return float(price.total_price) * part
    return None


def _plain(name: str, is_amazon: bool) -> str:
    """The name without what may differ although the model is the same."""
    name = name.lower()
    if is_amazon:
        name = _VERSION.sub("", _REGION.sub("", name))
    return _SAME.sub("", re.sub(r"[._@]", "-", name))


def _names(model: str) -> list[str]:
    """The ID, and what is left of it without the company in front and without what `_THINKING` finds."""
    names = [model, model.rpartition("/")[2]]
    return list(dict.fromkeys([*names, *(_THINKING.sub("", name) for name in names)]))
