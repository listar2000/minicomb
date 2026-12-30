"""Finds settings that cannot work together, before a run starts. `settings.py` has checked each table by itself.

What a plug-in of minicomb cannot work with, it says itself: it may have a method `check`, which raises `SettingsError`.
This module only asks, so it knows no service, program or platform. A rule is here only if it is about several plug-ins,
such as whether an agent's sandbox can reach the model.

A refusal has to be certain, because nobody can overrule it. What is only likely to be a mistake is a note in
`cli/doubts.py`, such as an agent's model that its service does not list. A plug-in of someone's own is not asked. It
may expect that the run has started, and it can raise `SettingsError` when it is used.
"""

from __future__ import annotations

from dataclasses import fields, replace
from typing import Any
from urllib.parse import urlsplit

from minicomb.engine.plugins import Plugins, spec_of
from minicomb.errors import SettingsError
from minicomb.providers import ProviderSettings
from minicomb.settings import DEFAULT, AgentSettings, LLMSettings, TrialSettings, built_in


async def check_settings(plugins: Plugins) -> None:
    """Raise `SettingsError` for what shows without starting anything."""
    settings = plugins.settings
    if settings.trials != TrialSettings() and not _is_own(settings.trials.use):
        plugins.get("trials", "")
    for agent in settings.agents.values():
        if agent.model:
            _check_agent_or_solver(agent, plugins)
    # Only the requests of LLMs come from this machine, so only these can be tried here.
    llms: dict[str, list[LLMSettings]] = {}
    for llm in settings.llms.values():
        if llm.model and not _is_own(settings.provider(llm.provider).use):
            llms.setdefault(llm.provider, []).append(llm)
    for alias, asking in llms.items():
        provider = plugins.get("provider", alias)
        try:
            await provider.check(asking)
        except SettingsError as error:
            raise SettingsError(f"provider.{alias}: {error}") from None


def check_agent(agent: AgentSettings, provider: ProviderSettings, plugins: Plugins) -> None:
    """Raise `SettingsError` when the agent cannot work with its harness, its sandbox and `provider`."""
    try:
        sandbox = plugins.settings.sandbox(agent.sandbox)
        _check_sandbox(agent.sandbox, plugins)
        if not _is_own(agent.harness):
            _ask(plugins.get("harness", agent.harness), agent, provider)
            if provider.is_here and not _is_own(sandbox.use):
                raise SettingsError(
                    f"it works in a sandbox, where {provider.url} is not this machine; give the provider "
                    f'"{provider.name}" an address that the sandbox can reach'
                )
        address = urlsplit(provider.url)
        if not sandbox.network and provider.url and (address.scheme, address.port or 443) != ("https", 443):
            raise SettingsError(
                f"with `network = false` in sandbox.{agent.sandbox}, it reaches its model only over HTTPS at port 443, "
                f"and not at {provider.url}"
            )
        if not _is_own(sandbox.use):
            hosts = (address.hostname,) if address.hostname else ()
            _ask(plugins.get("sandbox", agent.sandbox), replace(spec_of(sandbox), reachable=hosts))
    except SettingsError as error:
        raise SettingsError(f"agent.{agent.name}: {error}") from None


def _check_sandbox(name: str, plugins: Plugins) -> None:
    """Raise `SettingsError` when an agent wants another sandbox than its item can give it."""
    its, items = plugins.settings.sandbox(name), plugins.settings.sandbox(DEFAULT)
    shares = plugins.get("sandbox", DEFAULT).mounts
    for each in fields(its):
        if each.name in ("use", "options") or (shares and each.name != "name"):
            if getattr(its, each.name) != getattr(items, each.name):
                why = "all agents of an item share its machine" if shares else "an item stays with one provider"
                raise SettingsError(
                    f"`{each.name}` in sandbox.{name} cannot differ from that in sandbox.{DEFAULT}, because {why}"
                )


def _check_agent_or_solver(agent: AgentSettings, plugins: Plugins) -> None:
    """Raise `SettingsError` when the agent can neither work in a sandbox of minicomb nor be a solver. Which one it is
    shows only later, when the pipeline calls `solve`."""
    if _is_own(agent.harness):
        return
    provider = plugins.settings.provider(agent.provider)
    if _is_own(provider.use):  # It may give the agent another address than the settings have.
        provider = replace(provider, url="")
    try:
        check_agent(agent, provider, plugins)
    except SettingsError as error:
        if problem := _why_no_solver(agent, provider, plugins):
            is_known = agent.harness in built_in("harness")
            raise SettingsError(str(error) if is_known else f"{error}. For a solver: {problem}") from None


def _why_no_solver(agent: AgentSettings, provider: ProviderSettings, plugins: Plugins) -> str:
    if agent.env or agent.pass_env:
        return "it cannot have `env` or `pass_env`, because Harbor makes its sandbox"
    if not _is_own(plugins.settings.trials.use):
        try:
            _ask(plugins.get("trials", ""), agent, provider)
        except SettingsError as error:
            return str(error)
    return ""


def _ask(plugin: Any, *given: Any) -> None:
    if check := getattr(plugin, "check", None):
        check(*given)


def _is_own(use: str) -> bool:
    return ":" in use
