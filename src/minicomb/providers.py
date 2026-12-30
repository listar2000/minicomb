"""The providers: what the alias in front of a model stands for. See docs/providers/README.md."""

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

BUILT_IN = ("vercel", "bedrock")
"""The aliases that every machine has. They need only a key."""

_ALIAS = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")


@dataclass(frozen=True)
class ProviderSettings:
    """A service that has models, and how to reach it."""

    name: str
    """Its alias, which is what the settings write in front of a model."""
    use: str = ""
    """`vercel`, `bedrock`, `proxy`, or a plug-in as `package.module:Class`. An alias that is one of the first two needs
    none, and any other is a proxy without it."""
    url: str = ""
    region: str = ""
    """Only for `bedrock`."""
    key_env: str | None = None
    options: Mapping[str, Any] = field(default_factory=dict)
    """Arguments of a plug-in."""

    @property
    def service(self) -> str:
        """`vercel` or `bedrock`, for a program that knows these. Otherwise nothing, and there is only the address."""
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
        if use in BUILT_IN and self.url:
            raise SettingsError(f'provider.{self.name}.url: {use} has its own; for another address, use = "proxy"')
        if use != "bedrock" and self.region:
            raise SettingsError(f"provider.{self.name}.region: only bedrock has regions; leave it out")
        if use == "proxy" and not self.url:
            raise SettingsError(f'provider.{self.name}: it has no url; add one, such as url = "https://host/v1"')
        if use == "vercel":
            key_env = self.key_env or "AI_GATEWAY_API_KEY"
            return replace(self, use=use, url="https://ai-gateway.vercel.sh/v1", key_env=key_env)
        if use == "bedrock":
            region = self.region or "us-east-1"
            url = f"https://bedrock-runtime.{region}.amazonaws.com/openai/v1"
            return replace(self, use=use, url=url, region=region, key_env=self.key_env or "AWS_BEARER_TOKEN_BEDROCK")
        return replace(self, use=use)


def is_alias(name: str) -> bool:
    return _ALIAS.fullmatch(name) is not None


def home() -> Path:
    """The folder with what this machine has registered: `providers.toml`, and the keys in `.env`."""
    return Path(os.environ.get("MINICOMB_HOME") or Path.home() / ".minicomb")
