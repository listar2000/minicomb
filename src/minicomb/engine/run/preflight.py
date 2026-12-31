"""Finds settings that cannot work together, before a run starts. `settings.py` has checked each table by itself.

What a plug-in of minicomb cannot work with, it says itself: it may have a method `check`, which raises `SettingsError`.
This module only asks, so it knows no service, program or platform. A rule is here only if it is about several plug-ins,
such as whether an agent's sandbox can reach the model.

A refusal has to be certain, because nobody can overrule it. What is only likely to be a mistake is a note in
`cli/doubts.py`, such as an agent's model that its service does not list. A plug-in of someone's own is not asked. It
may expect that the run has started, and it can raise `SettingsError` when it is used.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any
from urllib.parse import urlsplit

from minicomb.engine.files.layers import try_machine
from minicomb.engine.run.plugins import Plugins, services, spec_of
from minicomb.errors import SettingsError
from minicomb.protocols import SandboxProvider
from minicomb.providers import ProviderSettings
from minicomb.settings import DEFAULT, AgentSettings, LLMSettings


async def check_settings(all_plugins: Sequence[Plugins], *, may_start: bool) -> None:
    """Raise `SettingsError` for what shows without starting anything. With `may_start`, also try whether this computer
    can be the machine of an item. What may cost something comes last, and only when nothing else is wrong."""
    for plugins in all_plugins:
        await _check_tables(plugins)
    for plugins in all_plugins if may_start else ():
        if machines := machines_to_try(plugins):
            await try_machine(machines, plugins.spec_for_agents())
    for plugins in all_plugins:
        await _check_models(plugins)


async def _check_tables(plugins: Plugins) -> None:
    settings = plugins.settings
    for name in settings.services.keys() & services.keys():
        plugins.get("service", name)
    for name in dict.fromkeys((DEFAULT, *settings.sandboxes)):
        _check_provider(name, plugins)
    for kind, tables in (("agent", settings.agents), ("llm", settings.llms)):
        for name, table in tables.items():
            if table.model and (provider := settings.provider(table.provider)).only_decides:
                raise SettingsError(f"{kind}.{name}: {provider.use} has only decision models, for a [decider.{name}]")
    for kind, tables in (("agent", settings.agents), ("llm", settings.llms), ("decider", settings.deciders)):
        for name, table in tables.items():
            if table.company and table.model:
                _check_company(f"{kind}.{name}", kind, settings.provider(table.provider))
    for agent in settings.agents.values():
        if agent.model:
            await _check_agent(agent, plugins)
    for decider in settings.deciders.values():
        if decider.model:
            provider = settings.provider(decider.provider)
            if not provider.decisions_url and not _is_own(provider.use):
                raise SettingsError(
                    f"decider.{decider.name}: {provider.use} has no decision models; docs/write/deciders.md says which "
                    "providers have them"
                )


def _check_company(table: str, kind: str, provider: ProviderSettings) -> None:
    """Raise `SettingsError` when nothing would come of the `company` in this table."""
    if kind == "decider":
        raise SettingsError(f"{table}.company: only agents and LLMs can have one; leave it out")
    if not provider.has_companies and (kind == "agent" or not _is_own(provider.use)):
        raise SettingsError(f"{table}.company: {provider.use} has no choice of companies; leave it out")


async def _check_models(plugins: Plugins) -> None:
    """Only the requests of LLMs and deciders come from this machine, so only these can be tried here. This may ask a
    model for a word, or a decision model a question."""
    settings = plugins.settings
    used: dict[str, list[LLMSettings]] = {}
    for table in (*settings.llms.values(), *settings.deciders.values()):
        if table.model and not _is_own(settings.provider(table.provider).use):
            used.setdefault(table.provider, []).append(table)
    for alias, asking in used.items():
        provider = plugins.get("provider", alias)
        try:
            await provider.check(asking)
        except SettingsError as error:
            raise SettingsError(f"provider.{alias}: {error}") from None


def machines_to_try(plugins: Plugins) -> SandboxProvider | None:
    """The provider of the items' machines, if they are on this computer and an agent will need one."""
    provider = plugins.get("sandbox", DEFAULT)
    needed = any(agent.model and not agent.service for agent in plugins.settings.agents.values())
    return provider if needed and getattr(provider, "is_here", False) else None


async def check_agent(agent: AgentSettings, provider: ProviderSettings, plugins: Plugins) -> None:
    """Raise `SettingsError` when the agent cannot work with its harness, its sandbox and `provider`."""
    try:
        if agent.service:
            raise SettingsError(f'only {agent.service} can run it, because its table has `service = "{agent.service}"`')
        sandbox = plugins.settings.sandbox(DEFAULT)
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
                f"with `network = false` in sandbox.{DEFAULT}, it reaches its model only over HTTPS at port 443, "
                f"and not at {provider.url}"
            )
        if not _is_own(sandbox.use):
            hosts = (address.hostname,) if address.hostname else ()
            await _ask(
                plugins.get("sandbox", DEFAULT),
                replace(spec_of(sandbox), reachable=hosts, privileged=agent.privileged),
            )
    except SettingsError as error:
        raise SettingsError(f"agent.{agent.name}: {error}") from None


def _check_provider(name: str, plugins: Plugins) -> None:
    """Raise `SettingsError` when a sandbox provider of someone's own lacks something that every one needs."""
    provider = plugins.get("sandbox", name)
    if absent := [each for each in ("create", "stop", "forget") if not hasattr(provider, each)]:
        use = plugins.settings.sandbox(name).use
        raise SettingsError(
            f"sandbox.{name}: {use} has no `{absent[0]}`; docs/setup/sandboxes/custom.md says what a provider needs"
        )


async def _check_agent(agent: AgentSettings, plugins: Plugins) -> None:
    """Raise `SettingsError` when neither its harness nor the service that runs it can work with the agent."""
    if not agent.service and _is_own(agent.harness):
        sandbox = plugins.settings.sandbox(DEFAULT)
        if agent.privileged and not _is_own(sandbox.use):
            try:
                await _ask(plugins.get("sandbox", DEFAULT), replace(spec_of(sandbox), privileged=True))
            except SettingsError as error:
                raise SettingsError(f"agent.{agent.name}: {error}") from None
        return
    provider = plugins.settings.provider(agent.provider)
    if _is_own(provider.use):  # It may give the agent another address than the settings have.
        provider = replace(provider, url="")
    if not agent.service:
        return await check_agent(agent, provider, plugins)
    if agent.service not in services:
        raise SettingsError(f"agent.{agent.name}: this pipeline has no service {agent.service!r}")
    if agent.env or agent.pass_env or agent.privileged or agent.company:
        raise SettingsError(
            f"agent.{agent.name}: it cannot have `env`, `pass_env`, `privileged` or `company`, because "
            f"{agent.service} runs it"
        )
    try:
        await plugins.get("service", agent.service).check_agent(agent, provider)
    except SettingsError as error:
        raise SettingsError(f"agent.{agent.name}: {plugins.clean(error)}") from None


async def _ask(plugin: Any, *given: Any) -> None:
    if check := getattr(plugin, "check", None):
        waits = check(*given)
        if waits is not None:  # It asks a program, and a cancellation ends that.
            await waits


def _is_own(use: str) -> bool:
    return ":" in use
