"""The plug-ins of a run, each made once, and what they get from the settings: their options, keys and sandboxes."""

from __future__ import annotations

import os
from typing import Any

from minicomb.errors import SettingsError
from minicomb.protocols import SandboxSpec
from minicomb.providers import ProviderSettings, home
from minicomb.settings import DEFAULT, SandboxSettings, Settings, load_plugin


class Plugins:
    def __init__(self, settings: Settings) -> None:
        """Raise `SettingsError` when the environment lacks a variable that `pass_env` names."""
        self.settings = settings
        self._made: dict[tuple[str, str], Any] = {}
        self.passed = _keys_to_pass(settings)
        """The variables that agents get in their sandboxes and the trial runner gets, by name. They are read once, so
        that the record knows every value that one of them has seen."""

    def get(self, kind: str, name: str) -> Any:
        """As `context.plugin`, but nothing is retried."""
        use, options = name, {}
        match kind:
            case "sandbox":
                sandbox = self.settings.sandbox(name)
                use, options = sandbox.use, sandbox.options
                name = name if name in self.settings.sandboxes else DEFAULT
            case "provider":
                provider = self.settings.provider(name)
                use, options = provider.use, {**provider.options, "url": provider.url, "key": key_of(provider)}
            case "trials":
                trials = self.settings.trials
                use, options = trials.use, trials.options
                if trials.pass_env:
                    options = {**options, "env": {name: self.passed[name] for name in trials.pass_env}}
        if (kind, name) not in self._made:
            try:
                self._made[kind, name] = load_plugin(kind, use, options)
            except SettingsError as error:
                if kind != "provider":
                    raise
                raise SettingsError(f"provider.{name}: {error}") from None  # Several can have the same `use`.
        return self._made[kind, name]


def spec_of(sandbox: SandboxSettings) -> SandboxSpec:
    """What the table says about the sandboxes to create."""
    return SandboxSpec(
        image=None if sandbox.build else sandbox.image,
        build=sandbox.build,
        cpus=sandbox.cpus,
        memory_mb=sandbox.memory_mb,
        network=sandbox.network,
        lifetime_s=sandbox.lifetime_s,
    )


def key_of(provider: ProviderSettings) -> str | None:
    """Raise `SettingsError` when the environment lacks the key."""
    return None if provider.key_env is None else _key_in(provider.key_env, f"provider.{provider.name}")


def _keys_to_pass(settings: Settings) -> dict[str, str]:
    tables = {f"agent.{agent.name}": agent.pass_env for agent in settings.agents.values()}
    tables["trials"] = settings.trials.pass_env
    return {name: _key_in(name, table) for table, names in tables.items() for name in names}


def _key_in(variable: str, table: str) -> str:
    if key := os.environ.get(variable, "").strip():
        return key
    raise SettingsError(
        f"{table}: the environment variable {variable} is not set; set it, or put it in a .env file beside the "
        f"settings or in {home()}"
    )
