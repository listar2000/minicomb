"""What a live test needs from the environment."""

import os
from collections.abc import Mapping
from dataclasses import dataclass

import pytest

MODAL_KEYS = ("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")
CLOUDS = {"modal": MODAL_KEYS, "sail": ("SAIL_API_KEY",)}
"""The built-in sandbox providers that need an account, with the variables for it."""


@dataclass(frozen=True)
class Service:
    """A model service that minicomb supports."""

    url: str
    key_env: str
    model_env: str
    """The variable with the service's ID of a cheap model that can use tools and JSON schemas."""
    says_cost: bool
    providers: Mapping[str, str]
    """What the program of each harness calls it. One that is missing gets only the address."""

    @property
    def key(self) -> str:
        return os.environ[self.key_env]

    @property
    def model(self) -> str:
        return os.environ[self.model_env]


GATEWAY = Service(
    "https://ai-gateway.vercel.sh/v1",
    "AI_GATEWAY_API_KEY",
    "MINICOMB_LIVE_MODEL",
    says_cost=True,
    providers={"pi": "vercel-ai-gateway"},
)
"""Vercel AI Gateway. Claude Code needs its model to be a Claude model."""

BEDROCK = Service(
    "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1",
    "AWS_BEARER_TOKEN_BEDROCK",
    "MINICOMB_LIVE_BEDROCK_MODEL",
    says_cost=False,
    providers={"pi": "amazon-bedrock", "claude-code": "bedrock"},
)


def missing(*names: str) -> str | None:
    """Why a test that needs these variables cannot run, or None when it can."""
    unset = [name for name in names if not os.environ.get(name)]
    return f"needs {' and '.join(unset)} in the environment" if unset else None


def needs(*names: str) -> pytest.MarkDecorator:
    """Skip a module's tests unless these variables are set."""
    reason = missing(*names)
    return pytest.mark.skipif(reason is not None, reason=reason or "")


SERVICES = [
    pytest.param(service, id=name, marks=needs(service.key_env, service.model_env))
    for name, service in {"gateway": GATEWAY, "bedrock": BEDROCK}.items()
]
