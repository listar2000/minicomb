"""The plug-ins of a run, each made once, and the keys that the settings name."""

from __future__ import annotations

import os
from typing import Any

from minicomb.errors import SettingsError
from minicomb.settings import DEFAULT, EndpointSettings, Settings, load_plugin


class Plugins:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._made: dict[tuple[str, str], Any] = {}

    def get(self, kind: str, name: str) -> Any:
        """As `context.plugin`, but nothing is retried."""
        use, options = name, {}
        match kind:
            case "sandbox":
                sandbox = self._settings.sandbox(name)
                use, options = sandbox.use, sandbox.options
                name = name if name in self._settings.sandboxes else DEFAULT
            case "endpoint":
                endpoint = self._settings.endpoint(name)
                use, options = endpoint.use, {**endpoint.options, "url": endpoint.url, "key": key_of(endpoint)}
                name = name if name in self._settings.endpoints else DEFAULT
            case "trials":
                use, options = self._settings.trials.use, self._settings.trials.options
        if (kind, name) not in self._made:
            self._made[kind, name] = load_plugin(kind, use, options)
        return self._made[kind, name]


def key_of(endpoint: EndpointSettings) -> str | None:
    """Raise `SettingsError` when the environment lacks the key."""
    return None if endpoint.key_env is None else _key_in(endpoint.key_env, f"endpoint.{endpoint.name}")


def keys_to_pass(settings: Settings) -> dict[str, str]:
    """The variables that the agents' `pass_env` names. Raise `SettingsError` when the environment lacks one."""
    return {name: _key_in(name, f"agent.{agent.name}") for agent in settings.agents.values() for name in agent.pass_env}


def _key_in(variable: str, table: str) -> str:
    if key := os.environ.get(variable, "").strip():
        return key
    raise SettingsError(
        f"{table}: the environment variable {variable} is not set; set it, or put it in a .env file beside the settings"
    )
