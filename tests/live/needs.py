"""What a live test needs from the environment."""

import os
import shutil
import subprocess
from dataclasses import dataclass

import pytest

from minicomb.providers import ProviderSettings

MODAL_KEYS = ("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")
CLOUDS = {"modal": MODAL_KEYS, "sail": ("SAIL_API_KEY",)}
"""The built-in sandbox providers that need an account, with the variables for it."""


@dataclass(frozen=True)
class Service:
    """A provider that minicomb knows."""

    provider: ProviderSettings
    model_env: str
    """The variable with the service's ID of a cheap model that can use tools and JSON schemas."""
    says_cost: bool

    @property
    def key_env(self) -> str:
        return self.provider.key_env or ""

    @property
    def key(self) -> str:
        return os.environ[self.key_env]

    @property
    def model(self) -> str:
        return os.environ[self.model_env]


GATEWAY = Service(ProviderSettings("vercel").completed(), "MINICOMB_LIVE_MODEL", says_cost=True)
"""Vercel AI Gateway. Claude Code needs its model to be a Claude model."""

OPENROUTER = Service(ProviderSettings("openrouter").completed(), "MINICOMB_LIVE_OPENROUTER_MODEL", says_cost=True)

BEDROCK = Service(ProviderSettings("bedrock").completed(), "MINICOMB_LIVE_BEDROCK_MODEL", says_cost=False)


def missing(*names: str) -> str | None:
    """Why a test that needs these variables cannot run, or None when it can."""
    unset = [name for name in names if not os.environ.get(name)]
    return f"needs {' and '.join(unset)} in the environment" if unset else None


def lacks_docker() -> bool:
    """Whether the tests that need a running Docker are to be skipped. In CI this is an error, because a job that skips
    its tests would pass."""
    if shutil.which("docker") and not subprocess.run(["docker", "info"], capture_output=True).returncode:
        return False
    if os.environ.get("CI"):
        raise RuntimeError("Docker does not answer, so its tests cannot run")
    return True


def needs(*names: str) -> pytest.MarkDecorator:
    """Skip a module's tests unless these variables are set."""
    reason = missing(*names)
    return pytest.mark.skipif(reason is not None, reason=reason or "")


SERVICES = [
    pytest.param(service, id=name, marks=needs(service.key_env, service.model_env))
    for name, service in {"gateway": GATEWAY, "openrouter": OPENROUTER, "bedrock": BEDROCK}.items()
]
