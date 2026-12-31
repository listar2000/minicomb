"""Settings and plug-ins: what a mistake says, and what it must never show."""

import sys
import traceback

import pytest

from minicomb import SettingsError
from minicomb.settings import SOURCE, Settings, load_plugin, load_settings

KEY = "sk-secret-0123456789"


@pytest.fixture
def load(tmp_path):
    def load(text: str, overrides: dict[str, str] | None = None) -> Settings:
        file = tmp_path / "minicomb.toml"
        file.write_text(text)
        return load_settings(file, overrides)

    return load


@pytest.mark.parametrize(
    ("text", "would_work"),
    [
        ("attempts = 5", 'did you mean "run.attempts"?'),
        ("[agent.writer]\ntemperature = 0", "options"),
        ('[agent.writer]\nname = "editor"', "model"),
        ('[agent]\nmodel = "some/model"', "[agent.default]"),
        ("[run]\nat_once = true", "a whole number"),
        ("[run]\nat_once = 0", "at least 1"),
        ("[run]\nretries = -1", "at least 0"),
        ("[sandbox.default]\ncpus = 0", "above 0"),
        ('[sandbox.default]\nimage = "debian:12"\nbuild = "images/tools"', "choose one"),
        ('[agent.default]\npass_env = ["TOKEN"]', "[agent.writer]"),
        ('[agent.writer]\nenv = ["AWS_REGION"]', "a table"),
        ("[agent.writer]\nenv = { TRIES = 3 }", "a string"),
        ('[agent.writer]\nmodel = "some/model"', '"vercel:company/model"'),
        ('[agent.writer]\nmodel = "vercel:"', '"vercel:company/model"'),
        ('[agent.writer]\nprovider = "vercel"\nmodel = "some/model"', "in front of the model"),
        ('[agent.writer]\nmodel = "vercle:some/model"', 'did you mean "vercel"?'),
        ('[agent.writer]\nmodel = "plans:some/model"', "minicomb providers add plans --url URL"),
        ('[provider]\nurl = "https://host/v1"', "[provider.vercel]"),
        ('[provider.lab]\n[agent.writer]\nmodel = "lab:some/model"', 'url = "https://host/v1"'),
        ('[provider.vercel]\nurl = "https://host/v1"\n[llm.judge]\nmodel = "vercel:a/b"', 'use = "proxy"'),
        ('[provider.vercel]\nregion = "eu"\n[llm.judge]\nmodel = "vercel:a/b"', "only bedrock has regions"),
    ],
)
def test_a_mistake_says_what_would_work(load, text, would_work):
    with pytest.raises(SettingsError) as error:
        load(text)
    assert would_work in str(error.value)


@pytest.mark.parametrize(
    ("text", "overrides"),
    [
        (f'[provider.lab]\nkey = "{KEY}"', {}),
        (f'[provider.lab]\nkey_env = "{KEY}"', {}),
        (f'[provider.lab]\nkey_env = ["{KEY}"]', {}),
        (f"[provider.lab]\nkey_env = {KEY}", {}),
        ("", {"provider.lab.key": KEY}),
        (f'[agent.writer]\npass_env = ["{KEY}"]', {}),
        (f'[agent.writer.env]\n"{KEY}" = "x"', {}),
        (f'[agent.writer]\nenv = {{ TOKEN = ["{KEY}"] }}', {}),
        (f'[service.harbor]\npass_env = ["{KEY}"]', {}),
        (f'[service.harbor.options.env]\nTOKEN = "{KEY}"', {}),
        ("", {"provider.lab.options": KEY}),
        (f'[agent.writer]\nmodel = "{KEY}"', {}),
        (f'[provider."{KEY}!"]\nurl = "https://host/v1"', {}),
    ],
)
def test_a_key_in_the_wrong_place_is_an_error_that_does_not_show_it(load, text, overrides):
    with pytest.raises(SettingsError) as error:
        load(text, overrides)
    assert KEY not in "".join(traceback.format_exception(error.value))


def test_overriding_the_image_or_the_build_replaces_the_other_one(load, tmp_path):
    image, build = '[sandbox.default]\nimage = "debian:12"', '[sandbox.default]\nbuild = "old"'

    # `tools` has no table, so it starts with what `default` has.
    for name in ("default", "tools"):
        built = load(image, {f"sandbox.{name}.build": "new"}).sandbox(name)
        assert (built.image, built.build) == (None, tmp_path / "new")
        pulled = load(build, {f"sandbox.{name}.image": "ubuntu:24.04"}).sandbox(name)
        assert (pulled.image, pulled.build) == ("ubuntu:24.04", None)


def test_a_plugin_that_cannot_be_made_says_why_without_showing_the_key(tmp_path, monkeypatch):
    (tmp_path / "failing_plugin.py").write_text(
        "class Endpoint:\n    def __init__(self, url, key):\n        raise ValueError(f'bad header {key!r}')\n"
    )
    monkeypatch.syspath_prepend(tmp_path)

    # A key read from a file often ends in a newline, which `repr` writes differently.
    with pytest.raises(SettingsError, match="bad header") as error:
        load_plugin("provider", "failing_plugin:Endpoint", {"url": "http://localhost/v1", "key": f"{KEY}\n"})

    assert KEY not in "".join(traceback.format_exception(error.value))


def test_a_built_in_plugin_without_its_extra_says_what_to_install(monkeypatch):
    monkeypatch.setitem(sys.modules, "minicomb.plugins.sandboxes.modal", None)  # Importing it now fails.

    with pytest.raises(SettingsError, match=rf"minicomb\[modal\] @ git\+https\S+@{SOURCE}"):
        load_plugin("sandbox", "modal", {})
