"""Settings: what each name means, and what a mistake in them says."""

from pathlib import Path

import pytest

from minicomb import SettingsError
from minicomb.plugins.endpoint import OpenAIEndpoint
from minicomb.plugins.harnesses.claude_code import ClaudeCodeHarness
from minicomb.providers import ProviderSettings
from minicomb.settings import (
    AgentSettings,
    LLMSettings,
    RunSettings,
    SandboxSettings,
    Settings,
    TrialSettings,
    load_plugin,
    load_settings,
)

EVERY_TABLE = """
[run]
at_once = 8
attempts = 5
retries = 1
retry_wait_s = 0.5
item_timeout_s = 7200

[pipeline]
rounds = 2
tone = "plain"

[provider.other]
use = "my_package.endpoints:Local"
url = "http://localhost:8000/v1"
key_env = "LOCAL_KEY"
options = { region = "eu" }

[sandbox.big]
use = "modal"
image = "ubuntu:24.04"
cpus = 8
memory_mb = 16384
network = false
lifetime_s = 60
options = { app = "mine" }

[agent.judge]
harness = "claude-code"
model = "other:some/model"
sandbox = "big"
reply_timeout_s = 60
options = { reasoning = { effort = "high" } }

[llm.editor]
model = "other:small/model"
options = { temperature = 0 }

[trials]
use = "my_package.trials:Runner"
options = { environment = "modal" }
"""


def load(folder: Path, text: str, overrides: dict[str, str] | None = None) -> Settings:
    file = folder / "minicomb.toml"
    file.write_text(text)
    return load_settings(file, overrides)


def test_every_table_is_read(tmp_path):
    settings = load(tmp_path, EVERY_TABLE)

    assert settings.run == RunSettings(at_once=8, attempts=5, retries=1, retry_wait_s=0.5, item_timeout_s=7200)
    assert settings.pipeline == {"rounds": 2, "tone": "plain"}
    assert settings.provider("other") == ProviderSettings(
        "other",
        use="my_package.endpoints:Local",
        url="http://localhost:8000/v1",
        key_env="LOCAL_KEY",
        options={"region": "eu"},
    )
    assert settings.sandbox("big") == SandboxSettings(
        "big",
        "modal",
        image="ubuntu:24.04",
        cpus=8,
        memory_mb=16384,
        network=False,
        lifetime_s=60,
        options={"app": "mine"},
    )
    assert settings.agent("judge") == AgentSettings(
        "judge", "claude-code", "some/model", "other", "big", 60, {"reasoning": {"effort": "high"}}
    )
    assert settings.llm("editor") == LLMSettings("editor", "small/model", "other", {"temperature": 0})
    assert settings.trials == TrialSettings("my_package.trials:Runner", {"environment": "modal"})


def test_a_table_has_the_built_in_value_for_each_key_it_leaves_out(tmp_path):
    settings = load(
        tmp_path,
        """
        [agent.default]
        harness = "claude-code"
        reply_timeout_s = 5
        [agent.judge]
        model = "vercel:some/model"
        """,
    )

    assert settings.agent("judge") == AgentSettings("judge", model="some/model", provider="vercel"), (
        "a table must not inherit"
    )
    assert settings.run == RunSettings()
    assert load_settings(None) == Settings()


def test_a_name_without_a_table_uses_the_default_table(tmp_path):
    settings = load(
        tmp_path,
        """
        [agent.default]
        model = "vercel:agent/model"
        [llm.default]
        model = "vercel:llm/model"
        [sandbox.default]
        image = "debian:12"
        """,
    )

    assert settings.agent("writer") == AgentSettings("writer", model="agent/model", provider="vercel")
    assert settings.llm("editor") == LLMSettings("editor", model="llm/model", provider="vercel")
    assert settings.sandbox("tools") == SandboxSettings("tools", image="debian:12")


def test_a_name_with_neither_a_table_nor_a_default_is_an_error_except_for_docker(tmp_path):
    settings = load(tmp_path, '[agent.judge]\nmodel = "vercel:some/model"')

    for look_up in (settings.agent, settings.llm, settings.provider):
        with pytest.raises(SettingsError, match="writer"):
            look_up("writer")

    assert settings.sandbox("writer") == SandboxSettings("writer"), "without any sandbox table, Docker is used"
    with pytest.raises(SettingsError, match="writer"):
        load(tmp_path, "[sandbox.big]\ncpus = 8").sandbox("writer")


def test_an_override_changes_one_value_and_keeps_the_others(tmp_path):
    settings = load(
        tmp_path,
        """
        [run]
        retries = 7
        [agent.default]
        harness = "claude-code"
        model = "vercel:a/small"
        options = { reasoning = { effort = "low", summary = true } }
        """,
        {
            "run.at_once": "9",
            "sandbox.default.network": "false",
            "pipeline.tone": '"3"',
            "agent.judge.options.reasoning.effort": "high",
            "agent.default.model": "vercel:b/large",
        },
    )

    assert settings.run == RunSettings(at_once=9, retries=7)
    assert settings.sandbox("default").network is False
    assert settings.pipeline == {"tone": "3"}
    for name, effort in (("writer", "low"), ("judge", "high")):  # Neither has a table, so both start with `default`.
        options = {"reasoning": {"effort": effort, "summary": True}}
        assert settings.agent(name) == AgentSettings(name, "claude-code", "b/large", "vercel", options=options)


def test_a_mistake_is_an_error_that_names_the_key_and_the_file(tmp_path):
    for text, key in (
        # Unknown keys
        ('[agent.writer]\nmodle = "some/model"', '"modle"; did you mean "model"?'),
        ("[run]\nat_onse = 2", "at_onse"),
        ('[trials]\nenvironment = "modal"', "environment"),
        ('[agents.writer]\nmodel = "some/model"', '"agents"; did you mean "agent"?'),
        # Wrong types
        ('[run]\nat_once = "many"', "at_once"),
        ("[agent.writer]\nmodel = 3", "model"),
        ('[sandbox.default]\nnetwork = "no"', "network"),
        ('[llm.default]\noptions = "fast"', "options"),
        # Not TOML
        ("[run\n", "minicomb.toml"),
    ):
        with pytest.raises(SettingsError) as error:
            load(tmp_path, text)
        assert key in str(error.value)
        assert "minicomb.toml" in str(error.value)

    for overrides, key in (
        ({"run.at_onse": "2"}, "at_onse"),
        ({"run.at_once": "many"}, "at_once"),
        ({"sandbox.default.image": "debian:12", "sandbox.default.build": "images/tools"}, "choose one"),
    ):
        with pytest.raises(SettingsError, match=f"^--set: .*{key}"):
            load(tmp_path, "", overrides)


def test_a_relative_build_folder_starts_at_the_settings_file(tmp_path, monkeypatch):
    (tmp_path / "project").mkdir()
    monkeypatch.chdir(tmp_path)

    settings = load(Path("project"), '[sandbox.default]\nbuild = "images/tools"')

    build = settings.sandbox("default").build
    assert build == tmp_path / "project/images/tools", "a whole path, because a step may change the current folder"


def test_a_plugin_is_named_by_a_built_in_name_or_by_module_and_attribute(tmp_path, monkeypatch):
    (tmp_path / "machines_plugin.py").write_text(
        "class Provider:\n    def __init__(self, region):\n        self.region = region\n"
    )
    monkeypatch.syspath_prepend(tmp_path)

    assert isinstance(load_plugin("harness", "claude-code", {}), ClaudeCodeHarness)
    assert isinstance(load_plugin("provider", "proxy", {"url": "http://localhost/v1", "key": "k"}), OpenAIEndpoint)
    assert load_plugin("sandbox", "machines_plugin:Provider", {"region": "eu"}).region == "eu"


def test_a_mistake_in_a_plugins_name_or_options_is_an_error_that_says_what_would_work(tmp_path, monkeypatch):
    (tmp_path / "strict_plugin.py").write_text("class Provider:\n    def __init__(self, region='us'):\n        pass\n")
    monkeypatch.syspath_prepend(tmp_path)

    for use, options, named in (
        ("dokcer", {}, ("dokcer", "docker", "modal")),
        ("no_such_module:Provider", {}, ("no_such_module",)),
        ("strict_plugin:Provdier", {}, ("Provdier",)),
        ("strict_plugin:Provider", {"regoin": "eu"}, ('"regoin"; did you mean "region"?',)),
    ):
        with pytest.raises(SettingsError) as error:
            load_plugin("sandbox", use, options)
        for name in named:
            assert name in str(error.value)
