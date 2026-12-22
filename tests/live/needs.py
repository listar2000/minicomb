"""What a live test needs from the environment."""

import os

import pytest

OPENROUTER_KEY = "OPENROUTER_API_KEY"
OPENROUTER_URL = "https://openrouter.ai/api/v1"
MODAL_KEYS = ("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")

MODEL = "MINICOMB_LIVE_MODEL"
"""The OpenRouter ID of a cheap model that can use tools and JSON schemas. Claude Code needs it to be a Claude model."""


def missing(*names: str) -> str | None:
    """Why a test that needs these variables cannot run, or None when it can."""
    unset = [name for name in names if not os.environ.get(name)]
    return f"needs {' and '.join(unset)} in the environment" if unset else None


def needs(*names: str) -> pytest.MarkDecorator:
    """Skip a module's tests unless these variables are set."""
    reason = missing(*names)
    return pytest.mark.skipif(reason is not None, reason=reason or "")
