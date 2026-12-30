"""Finds settings that cannot work together, before a run starts. `settings.py` has checked each table by itself.

What a plug-in of minicomb cannot work with, it says itself: it may have a method `check`, which raises `SettingsError`.
This module only asks, so it knows no service, program or platform. A rule is here only if it is about several plug-ins,
such as whether an agent's sandbox can reach the model.

A refusal has to be certain, because nobody can overrule it. What is only likely to be a mistake is a note in
`cli/doubts.py`. A plug-in of someone's own is not asked. It may expect that the run has started, and it can raise
`SettingsError` when it is used.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from urllib.parse import urlsplit

from minicomb.engine.plugins import Plugins, spec_of
from minicomb.errors import SettingsError
from minicomb.providers import ProviderSettings
from minicomb.settings import DEFAULT, AgentSettings, TrialSettings, built_in


async def check_settings(plugins: Plugins) -> None:
    """Raise `SettingsError` for what shows without starting anything. It asks the services which models they have."""
    settings = plugins.settings
    if settings.trials != TrialSettings() and not _is_own(settings.trials.use):
        plugins.get("trials", "")
    models: dict[str, dict[str, None]] = {}
    for table in (*settings.agents.values(), *settings.llms.values()):
        if table.model:
            models.setdefault(table.provider, {})[table.model] = None
            if isinstance(table, AgentSettings) and not _is_own(table.harness):
                _check_agent_or_solver(table, plugins)
    for alias, used in models.items():
        if not _is_own(settings.provider(alias).use):
            try:
                await plugins.get("provider", alias).check([*used])
            except SettingsError as error:
                raise SettingsError(f"provider.{alias}: {error}") from None


def check_agent(agent: AgentSettings, provider: ProviderSettings, plugins: Plugins) -> None:
    """Raise `SettingsError` when the agent cannot work with its harness, its sandbox and `provider`."""
    try:
        if not _is_own(agent.harness):
            _ask(plugins.get("harness", agent.harness), agent, provider)
        sandbox = plugins.settings.sandbox(agent.sandbox)
        if not _is_own(sandbox.use):
            if provider.is_here:
                raise SettingsError(
                    f"it works in a sandbox, where {provider.url} is not this machine; give the provider "
                    f'"{provider.name}" an address that the sandbox can reach'
                )
            spec = replace(spec_of(sandbox), reachable=urlsplit(provider.url).hostname)
            _ask(plugins.get("sandbox", agent.sandbox), spec)
        address = urlsplit(provider.url)
        if not sandbox.network and provider.url and (address.scheme, address.port or 443) != ("https", 443):
            raise SettingsError(
                f"with `network = false` in sandbox.{agent.sandbox}, it reaches its model only over HTTPS at port 443, "
                f"and not at {provider.url}"
            )
    except SettingsError as error:
        raise SettingsError(f"agent.{agent.name}: {error}") from None


def _check_agent_or_solver(agent: AgentSettings, plugins: Plugins) -> None:
    """Only a call of `solve` makes an agent a solver, and that comes later. So the agent is refused if it can be
    neither."""
    provider = plugins.settings.provider(agent.provider)
    try:
        return check_agent(agent, provider, plugins)
    except SettingsError as error:
        problem = error
    if agent.sandbox != DEFAULT or agent.env or agent.pass_env:  # A solver has none of these.
        raise problem
    if not _is_own(plugins.settings.trials.use):
        try:
            _ask(plugins.get("trials", ""), agent, provider)
        except SettingsError as error:
            if agent.harness not in built_in("harness"):
                problem = SettingsError(f"{problem}. For a solver: {error}")
            raise problem from None


def _ask(plugin: Any, *given: Any) -> None:
    if check := getattr(plugin, "check", None):
        check(*given)


def _is_own(use: str) -> bool:
    return ":" in use
