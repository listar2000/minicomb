"""The plug-ins of a run, each made once, and the keys that the settings name."""

from __future__ import annotations

import os
from typing import Any

from minicomb.errors import SettingsError
from minicomb.settings import DEFAULT, EndpointSettings, Settings, load_plugin


class Plugins:
    def __init__(self, settings: Settings) -> None:
        """Raise `SettingsError` when the environment lacks a variable that `pass_env` names."""
        self._settings = settings
        self._made: dict[tuple[str, str], Any] = {}
        self.passed = _keys_to_pass(settings)
        """The variables that agents get in their sandboxes and the trial runner gets, by name. They are read once, so
        that the record knows every value that one of them has seen."""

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
                trials = self._settings.trials
                use, options = trials.use, trials.options
                if trials.pass_env:
                    options = {**options, "env": {name: self.passed[name] for name in trials.pass_env}}
        if (kind, name) not in self._made:
            self._made[kind, name] = load_plugin(kind, use, options)
        return self._made[kind, name]


def key_of(endpoint: EndpointSettings) -> str | None:
    """Raise `SettingsError` when the environment lacks the key."""
    return None if endpoint.key_env is None else _key_in(endpoint.key_env, f"endpoint.{endpoint.name}")


def _keys_to_pass(settings: Settings) -> dict[str, str]:
    tables = {f"agent.{agent.name}": agent.pass_env for agent in settings.agents.values()}
    tables["trials"] = settings.trials.pass_env
    return {name: _key_in(name, table) for table, names in tables.items() for name in names}


def _key_in(variable: str, table: str) -> str:
    if key := os.environ.get(variable, "").strip():
        return key
    raise SettingsError(
        f"{table}: the environment variable {variable} is not set; set it, or put it in a .env file beside the settings"
    )
