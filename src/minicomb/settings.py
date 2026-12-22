"""The settings: what each name in a pipeline means. See docs/settings.md."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT = "default"
"""The table used for a name that has no table of its own."""


@dataclass(frozen=True)
class RunSettings:
    at_once: int = 4
    """How many items run at the same time."""
    attempts: int = 3
    """How many attempts a loop gets, unless the call says otherwise."""
    retries: int = 3
    """How often an operation is tried again after a transient error."""
    retry_wait_s: float = 5
    """The wait before the first retry. Each later wait is twice as long."""
    item_timeout_s: float | None = None


@dataclass(frozen=True)
class EndpointSettings:
    name: str = DEFAULT
    use: str = "openai"
    url: str = ""
    key_env: str | None = None
    options: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SandboxSettings:
    name: str = DEFAULT
    use: str = "docker"
    image: str | None = "python:3.12"
    build: Path | None = None
    cpus: float = 2
    memory_mb: int = 4096
    network: bool = True
    lifetime_s: float = 6 * 3600
    """The provider stops a sandbox after this long, even in the middle of a loop."""
    options: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentSettings:
    name: str = DEFAULT
    harness: str = "basic"
    model: str = ""
    endpoint: str = DEFAULT
    sandbox: str = DEFAULT
    turn_timeout_s: float = 3600
    """A longer turn is stopped, and the checks run on the files as they are then."""
    options: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LLMSettings:
    name: str = DEFAULT
    model: str = ""
    endpoint: str = DEFAULT
    options: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TrialSettings:
    use: str = "harbor"
    options: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Settings:
    run: RunSettings = RunSettings()
    agents: Mapping[str, AgentSettings] = field(default_factory=dict)
    llms: Mapping[str, LLMSettings] = field(default_factory=dict)
    endpoints: Mapping[str, EndpointSettings] = field(default_factory=dict)
    sandboxes: Mapping[str, SandboxSettings] = field(default_factory=dict)
    trials: TrialSettings = TrialSettings()
    pipeline: Mapping[str, Any] = field(default_factory=dict)
    """Keyword arguments for the pipeline."""

    def agent(self, name: str) -> AgentSettings:
        """The settings of `name`, or of `default` under that name. Raise `SettingsError` when neither exists."""
        raise NotImplementedError

    def llm(self, name: str) -> LLMSettings:
        raise NotImplementedError

    def endpoint(self, name: str) -> EndpointSettings:
        raise NotImplementedError

    def sandbox(self, name: str) -> SandboxSettings:
        """As `agent`, but Docker with its defaults when the settings have no sandbox table at all."""
        raise NotImplementedError


def load_settings(path: Path | None, overrides: Mapping[str, str] | None = None) -> Settings:
    """Read `minicomb.toml`. `path` None gives the defaults.

    `overrides` maps a dotted key, such as `agent.writer.model`, to a value, read as TOML when it parses and as a
    string otherwise. A name that has no table yet starts with a copy of `default`'s. An unknown key, a wrong type or
    bad TOML raises `SettingsError` naming the key and the file. A relative `build` path is read from the settings
    file's folder.
    """
    raise NotImplementedError


def load_plugin(kind: str, use: str, options: Mapping[str, Any]) -> Any:
    """Make the plug-in that `use` names. `kind` is `endpoint`, `harness`, `sandbox` or `trials`.

    Raise `SettingsError` when the name is unknown, listing the built-in names, or when the options do not fit.
    """
    raise NotImplementedError
