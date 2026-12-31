"""The providers: what the alias in front of a model stands for. See docs/setup/providers/README.md."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from minicomb.errors import SettingsError


@dataclass(frozen=True)
class _Service:
    """A service that minicomb knows, so that it needs only a key. Its API is OpenAI-compatible, but for a decider."""

    url: str
    key_env: str
    """The usual variable for its key."""
    region: str = ""
    """The one it has if nobody says another, for a service whose `url` has a place for it."""
    decisions_url: str = ""
    """Where its decision models are, if it has any."""
    has_others: bool = True
    """Whether it has models that write, for agents and LLMs."""
    is_relayed: bool = True
    """Whether an agent reaches it through the relay. The programs find Amazon Bedrock and sign in there by themselves,
    and its answers are not text."""


_SERVICES = {
    "vercel": _Service(
        "https://ai-gateway.vercel.sh/v1",
        "AI_GATEWAY_API_KEY",
        decisions_url="https://ai-gateway.vercel.sh/typesafe/v1/systemone",
    ),
    "openrouter": _Service(
        "https://openrouter.ai/api/v1",
        "OPENROUTER_API_KEY",
        decisions_url="https://openrouter.ai/api/v1/systemone",
    ),
    "bedrock": _Service(
        "https://bedrock-runtime.{region}.amazonaws.com/openai/v1",
        "AWS_BEARER_TOKEN_BEDROCK",
        region="us-east-1",
        is_relayed=False,
    ),
    "typesafe": _Service(
        "https://api.typesafe.ai/v1",
        "TYPESAFE_API_KEY",
        decisions_url="https://api.typesafe.ai/v1/systemone",
        has_others=False,
    ),
}
"""To add one, a line here is enough. If the program of a harness knows the service too, its `run` can say so. If
several companies run its models, look whether a session stays with one of them, as contributing/testing.md says."""

BUILT_IN = tuple(_SERVICES)
"""The aliases that every machine has."""

KINDS = (*BUILT_IN, "proxy")
"""What a provider can `use`, besides a plug-in of someone's own."""

_ALIAS = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")


@dataclass(frozen=True)
class ProviderSettings:
    """A service that has models, and how to reach it."""

    name: str
    """Its alias, which is what the settings write in front of a model."""
    use: str = ""
    """One of `KINDS`, or a plug-in as `package.module:Class`. An alias in `BUILT_IN` needs none, and any other is a
    proxy without it."""
    url: str = ""
    region: str = ""
    """Only for a service that has regions, as `bedrock` does."""
    key_env: str | None = None
    options: Mapping[str, Any] = field(default_factory=dict)
    """Arguments of a plug-in."""

    @property
    def decisions_url(self) -> str:
        """Where deciders send their requests, or nothing if a provider of minicomb's own has no decision models. A
        plug-in of someone's own knows it by itself."""
        if service := _SERVICES.get(self.use):
            return service.decisions_url
        return f"{self.url.rstrip('/')}/systemone" if self.use == "proxy" else ""

    @property
    def is_relayed(self) -> bool:
        """Whether the requests of agents go through a relay, which has the key and notes what each answer cost."""
        return self.use not in _SERVICES or _SERVICES[self.use].is_relayed

    @property
    def only_decides(self) -> bool:
        """Whether it has only decision models, so that no agent or LLM can use it."""
        return self.use in _SERVICES and not _SERVICES[self.use].has_others

    @property
    def service(self) -> str:
        """Which of `BUILT_IN` it is, for a program that knows them too. Otherwise nothing, and there is only the
        address."""
        return self.use if self.use in BUILT_IN else ""

    @property
    def is_here(self) -> bool:
        """Whether its address means the machine that asks, so that a sandbox would look for it in itself."""
        host = urlsplit(self.url).hostname or ""
        try:
            address = ip_address(host)
            return address.is_loopback or address.is_unspecified
        except ValueError:
            return host == "localhost" or host.endswith(".localhost")

    def completed(self) -> ProviderSettings:
        """With what goes without saying: the address of a service that has only one, its region, and the usual variable
        for its key. Raise `SettingsError` for something that this kind of provider lacks or cannot have."""
        use = self.use or (self.name if self.name in BUILT_IN else "proxy")
        service = _SERVICES.get(use)
        if service and self.url:
            raise SettingsError(f'provider.{self.name}.url: {use} has its own; for another address, use = "proxy"')
        if self.region and not (service and service.region):
            raise SettingsError(f"provider.{self.name}.region: {use} has no regions; leave it out")
        if use == "proxy" and not self.url:
            raise SettingsError(f'provider.{self.name}: it has no url; add one, such as url = "https://host/v1"')
        if not service:
            return replace(self, use=use)
        region = self.region or service.region
        url = service.url.format(region=region)
        return replace(self, use=use, url=url, region=region, key_env=self.key_env or service.key_env)


def is_alias(name: str) -> bool:
    return _ALIAS.fullmatch(name) is not None


def home() -> Path:
    """The folder with what this machine has registered: `providers.toml`, and the keys in `.env`."""
    return Path(os.environ.get("MINICOMB_HOME") or Path.home() / ".minicomb")
