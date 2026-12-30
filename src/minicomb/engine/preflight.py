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

from minicomb.engine.plugins import Plugins, services, spec_of
from minicomb.errors import SettingsError
from minicomb.providers import ProviderSettings
from minicomb.settings import DEFAULT, AgentSettings, LLMSettings, TrialSettings, built_in


async def check_settings(plugins: Plugins) -> None:
    """Raise `SettingsError` for what shows without starting anything."""
    settings = plugins.settings
    if settings.trials != TrialSettings() and not _is_own(settings.trials.use):
        plugins.get("trials", "")
    for name in settings.services.keys() & services.keys():
        plugins.get("service", name)
    for name in dict.fromkeys((DEFAULT, *settings.sandboxes)):
        _check_provider(name, plugins)
    for agent in settings.agents.values():
        if agent.model:
            _check_sandbox(agent, plugins)
            await _check_agent_or_solver(agent, plugins)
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


async def check_agent(agent: AgentSettings, provider: ProviderSettings, plugins: Plugins) -> None:
    """Raise `SettingsError` when the agent cannot work with its harness, its sandbox and `provider`."""
    try:
        sandbox = plugins.settings.sandbox(agent.sandbox)
        if not _is_own(agent.harness):
            await _ask(plugins.get("harness", agent.harness), agent, provider)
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
            await _ask(plugins.get("sandbox", agent.sandbox), replace(spec_of(sandbox), reachable=hosts))
    except SettingsError as error:
        raise SettingsError(f"agent.{agent.name}: {error}") from None


def not_for_a_solver(agent: AgentSettings) -> str:
    """What is wrong when the agent is a solver and has settings for its own sandbox, or an empty text."""
    given = [name for name in ("env", "pass_env", "privileged") if getattr(agent, name)]
    if not given:
        return ""
    keys = "; name the keys that Harbor needs in `pass_env` in [trials]" if "pass_env" in given else ""
    return f"a solver cannot have `{'` or `'.join(given)}`, because Harbor makes its sandbox{keys}"


def _check_provider(name: str, plugins: Plugins) -> None:
    """Raise `SettingsError` when a sandbox provider of someone's own lacks something that every one needs."""
    provider = plugins.get("sandbox", name)
    if absent := [each for each in ("mounts", "saves", "create", "stop", "forget") if not hasattr(provider, each)]:
        use = plugins.settings.sandbox(name).use
        raise SettingsError(
            f"sandbox.{name}: {use} has no `{absent[0]}`; docs/sandboxes/custom.md says what a provider needs"
        )


def _check_sandbox(agent: AgentSettings, plugins: Plugins) -> None:
    """Raise `SettingsError` when an agent wants another sandbox than its item can give it."""
    own, items = plugins.settings.sandbox(agent.sandbox), plugins.settings.sandbox(DEFAULT)
    shares = plugins.get("sandbox", DEFAULT).mounts
    if agent.privileged and not shares:
        raise SettingsError(
            f"agent.{agent.name}: `privileged` works only where an item has a machine of its own, as with `modal` and "
            f"`sail`, and not with `{items.use}`"
        )
    counts = {each.name for each in fields(own)} - {"name"} if shares else {"use", "options"}
    if different := [name for name in sorted(counts) if getattr(own, name) != getattr(items, name)]:
        why = f"with `{items.use}`, all agents of an item share one machine" if shares else "an item has one provider"
        raise SettingsError(
            f"agent.{agent.name}: sandbox.{agent.sandbox} has another `{'` and `'.join(different)}` than "
            f"sandbox.{DEFAULT}, but {why}; make them the same"
        )


async def _check_agent_or_solver(agent: AgentSettings, plugins: Plugins) -> None:
    """Raise `SettingsError` when the agent can neither work in a sandbox of minicomb nor be a solver. Which one it is
    shows only later, when the pipeline calls `solve`."""
    if _is_own(agent.harness):
        return
    provider = plugins.settings.provider(agent.provider)
    if _is_own(provider.use):  # It may give the agent another address than the settings have.
        provider = replace(provider, url="")
    try:
        await check_agent(agent, provider, plugins)
    except SettingsError as error:
        if problem := await _why_no_solver(agent, provider, plugins):
            if agent.harness in built_in("harness"):
                raise
            told = str(error).removeprefix(f"agent.{agent.name}: ")
            raise SettingsError(f"agent.{agent.name}: {problem}; if it is no solver: {told}") from None


async def _why_no_solver(agent: AgentSettings, provider: ProviderSettings, plugins: Plugins) -> str:
    if problem := not_for_a_solver(agent):
        return problem
    if not _is_own(plugins.settings.trials.use):
        try:
            await _ask(plugins.get("trials", ""), agent, provider)
        except SettingsError as error:
            return str(error)
    return ""


async def _ask(plugin: Any, *given: Any) -> None:
    if check := getattr(plugin, "check", None):
        waits = check(*given)
        if waits is not None:  # It asks a program, and a cancellation ends that.
            await waits


def _is_own(use: str) -> bool:
    return ":" in use
