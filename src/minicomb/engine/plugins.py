"""The plug-ins of a run, each made once, and what they get from the settings: their options, keys and sandboxes."""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import replace
from typing import Any
from urllib.parse import urlsplit

from minicomb.engine.secrets import Secrets
from minicomb.errors import SettingsError
from minicomb.protocols import Harness, SandboxSpec
from minicomb.providers import ProviderSettings, home
from minicomb.settings import DEFAULT, AgentSettings, SandboxSettings, Settings, built_in, load_plugin

_SETUP = """\
set -euo pipefail
command -v curl > /dev/null || { apt-get update && apt-get install -y curl ca-certificates; } || exit
"""


services: dict[str, Any] = {}
"""Each `Service` that the pipeline's code has made, by its name."""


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
            case "service":
                return self._service(name)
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

    def _service(self, name: str) -> Any:
        if ("service", name) not in self._made:
            table = self.settings.service(name)
            try:
                made = services[name].in_run(table.options, {key: self.passed[key] for key in table.pass_env})
                made.check()
            except SettingsError as error:
                raise SettingsError(f"service.{name}: {self.clean(error)}") from None
            self._made["service", name] = made
        return self._made["service", name]

    def clean(self, error: SettingsError) -> str:
        """What the code of a service says, without the keys that it got."""
        return Secrets(self.passed.values()).clean(str(error))

    def spec_for_agents(self, sandbox: str) -> SandboxSpec:
        """The sandbox of the table `sandbox`, for any agent of the settings: it has the program of each, and reaches
        each one's model. Someone else's plug-ins are made for this, so ask only in a run."""
        agents = [agent for agent in self.settings.agents.values() if agent.model and self._works_in_a_sandbox(agent)]
        harnesses = [self.get("harness", name) for name in sorted({agent.harness for agent in agents})]
        urls = [self.get("provider", name).url for name in sorted({agent.provider for agent in agents})]
        hosts = tuple(dict.fromkeys(host for url in urls if (host := urlsplit(url).hostname)))
        return replace(spec_of(self.settings.sandbox(sandbox)), setup=setup_of(harnesses), reachable=hosts)

    def _works_in_a_sandbox(self, agent: AgentSettings) -> bool:
        """Whether its harness is one of minicomb. Otherwise, it is the name or the class of an agent of Harbor."""
        if ":" not in agent.harness:
            return agent.harness in built_in("harness")
        try:
            harness = self.get("harness", agent.harness)
        except SettingsError:  # Harbor gives its agents arguments. A session with this harness gets the same error.
            return False
        return all(isinstance(getattr(harness, name, None), str) for name in ("install", "run"))


def setup_of(harnesses: Iterable[Harness]) -> str:
    """The script that installs these harnesses in an image."""
    return "\n".join([_SETUP, *(harness.install for harness in harnesses)])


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
    tables |= {f"service.{name}": service.pass_env for name, service in settings.services.items()}
    return {name: _key_in(name, table) for table, names in tables.items() for name in names}


def _key_in(variable: str, table: str) -> str:
    if key := os.environ.get(variable, "").strip():
        return key
    raise SettingsError(
        f"{table}: the environment variable {variable} is not set; set it, or put it in a .env file beside the "
        f"settings or in {home()}"
    )
