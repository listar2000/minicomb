"""The providers of this machine: which there are, and adding one."""

from __future__ import annotations

import json
import os
import sys
import tomllib
from collections.abc import Mapping
from getpass import getpass
from pathlib import Path
from typing import Any

from dotenv import dotenv_values, load_dotenv, set_key
from rich.text import Text

from minicomb.cli.text import READABLE, in_columns, path_here, typed, wrap
from minicomb.errors import SettingsError
from minicomb.providers import ProviderSettings, home, is_alias
from minicomb.settings import load_plugin, registered_providers


def key_files(folder: Path) -> list[Path]:
    """The files in which minicomb looks for keys, in this order: that of `folder`, which has the settings, and that of
    this machine. They need not be there."""
    return [folder / ".env", home() / ".env"]


def load_keys(folder: Path) -> None:
    """Read the `key_files`. A variable that is set already stays as it is."""
    for file in key_files(folder):
        load_dotenv(file)


def describe_providers(width: int) -> list[Text]:
    """The providers that every run on this machine can use, and whether their keys are there."""
    rows = [
        (Text(alias, "bold"), Text(provider.url or provider.use), _key_state(provider.key_env))
        for alias, provider in registered_providers().items()
    ]
    use = 'To use one, write its name in front of a model in minicomb.toml, such as "vercel:company/model".'
    return [
        *in_columns(*rows, width=width),
        Text(),
        *map(Text, wrap(use, min(width, READABLE))),
        Text(),
        Text("To add a provider, or to give one another key:"),
        typed("  minicomb providers add NAME --url URL"),
        typed("  minicomb providers add NAME"),
        Text("To change or remove one, edit this file:"),
        Text(f"  {path_here(home() / 'providers.toml')}"),
    ]


def _key_state(variable: str | None) -> Text:
    """Whether the key is there, and where a run in this folder would find it. It looks in the order of `key_files`."""
    if variable is None:
        return Text("no key needed")
    if variable in os.environ:
        there, where = os.environ[variable], "the environment"
    else:
        file = next((file for file in key_files(Path()) if variable in dotenv_values(file)), None)
        there, where = (dotenv_values(file)[variable], path_here(file)) if file else (None, "")
    if not (there or "").strip():
        return Text(f"{variable} is {'empty in ' + where if where else 'missing'}", "yellow")
    return Text(f"{variable} is in {where}", "green")


def add_provider(alias: str, given: Mapping[str, Any]) -> list[Text]:
    """Register a provider for every run on this machine, and ask for its key. A provider that is there already gets
    another key. `given` has the fields of its `ProviderSettings` that someone typed.

    Raise `SettingsError` before anything is written when something is wrong.
    """
    if not is_alias(alias):
        raise SettingsError(f'"{alias}" cannot be the name of a provider; it has only letters, digits, - and _')
    file, keys = home() / "providers.toml", home() / ".env"
    known = registered_providers().get(alias)
    text = file.read_text() if file.exists() else ""
    registered = alias in tomllib.loads(text).get("provider", {})
    if known and all(getattr(known, name) == value for name, value in given.items()):
        provider, given = known, {}
        if not known.key_env:
            raise SettingsError(f'the provider "{alias}" has no key; to give it one, add key_env in {path_here(file)}')
    elif registered:
        raise SettingsError(
            f'there is another provider "{alias}" already; choose a new name, or edit {path_here(file)}'
        )
    else:
        provider = ProviderSettings(alias, **given).completed()

    key = _ask(f"Key of {alias}{'' if provider.key_env else ' (empty if it needs none)'}: ")
    if provider.key_env and not key:
        raise SettingsError(f'the provider "{alias}" needs a key, and there was none; nothing was changed')
    if ":" not in provider.use:
        load_plugin("provider", provider.use, {"url": provider.url, "key": key or None})  # It checks both.

    variable = provider.key_env
    if key and provider != known and provider.service != alias:  # Never the usual variable, which has another key.
        variable = f"{alias.upper().replace('-', '_')}_KEY"
        others = [each.name for each in registered_providers().values() if each.key_env == variable]
        if others:
            raise SettingsError(
                f'the key of "{others[0]}" is in {variable} already; choose another name than "{alias}"'
            )
        given = {**given, "key_env": variable}
    home().mkdir(mode=0o700, parents=True, exist_ok=True)
    if variable and key:
        keys.touch(mode=0o600)
        set_key(keys, variable, key, follow_symlinks=True)
    if given:
        # A string in JSON is one in TOML too.
        lines = [f"[provider.{alias}]", *(f"{name} = {json.dumps(value)}" for name, value in given.items())]
        file.write_text("\n".join([*([text.rstrip("\n"), ""] if text.strip() else []), *lines, ""]))
    told = [Text(f'Every run on this machine can use it. For its models, write "{alias}:MODEL" in minicomb.toml.')]
    if variable and os.environ.get(variable, key) != key:
        told.append(Text(f"But {variable} is also set in this shell, to another value, and that one wins."))
    return told


def _ask(question: str) -> str:
    """What someone types, without showing it. A program can write it to the standard input."""
    return (getpass(question) if sys.stdin.isatty() else sys.stdin.readline()).strip()
