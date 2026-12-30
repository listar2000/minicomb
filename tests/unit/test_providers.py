"""Providers: what a machine has registered, what a run brings itself, and the command that adds one."""

import io
import json
import os
import pty
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from minicomb import SettingsError
from minicomb.cli import main
from minicomb.providers import ProviderSettings
from minicomb.settings import load_settings

KEY = "sk-secret-0123456789"
WRITER = '[agent.writer]\nmodel = "{}:some/model"\n'


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    # Setting one first makes the test forget what `.env` files add.
    for name in ("AI_GATEWAY_API_KEY", "AWS_BEARER_TOKEN_BEDROCK", "PROXY_KEY", "MY_LAB_KEY"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


@pytest.fixture
def providers(monkeypatch, capsys):
    """Runs `minicomb providers`, with `key` as the standard input, and returns the exit code and what it printed."""

    def providers(*arguments: str, key: str = KEY) -> tuple[int, str]:
        monkeypatch.setattr("sys.stdin", io.StringIO(f"{key}\n"))
        code = main(["providers", *arguments])
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    return providers


def load(text: str, overrides: dict[str, str] | None = None) -> dict[str, ProviderSettings]:
    Path("minicomb.toml").write_text(text)
    return dict(load_settings(Path("minicomb.toml"), overrides).providers)


def test_a_run_has_the_providers_that_it_uses_from_its_own_file_then_the_machine_then_the_built_in_ones(home):
    (home / "providers.toml").write_text(
        '[provider.proxy]\nurl = "https://machine/v1"\nkey_env = "PROXY_KEY"\n'
        '[provider.bedrock]\nregion = "eu-west-1"\n'
        '[provider.unused]\nurl = "https://unused/v1"\n'
    )

    assert load(WRITER.format("proxy"))["proxy"].url == "https://machine/v1"
    assert "eu-west-1" in load(WRITER.format("bedrock"))["bedrock"].url
    assert load(WRITER.format("vercel")).keys() == {"vercel"}
    own = load(WRITER.format("proxy") + '[provider.proxy]\nurl = "https://run/v1"\n')
    assert own == {"proxy": ProviderSettings("proxy", use="proxy", url="https://run/v1")}, "its key is another one's"


def test_an_override_can_choose_another_provider_and_change_one_value_of_it(home):
    (home / "providers.toml").write_text('[provider.proxy]\nurl = "https://machine/v1"\nkey_env = "PROXY_KEY"\n')

    changed = load(
        WRITER.format("not-here"),
        {"agent.writer.model": "proxy:some/model:free", "provider.proxy.url": "https://other/v1"},
    )

    assert changed == {"proxy": ProviderSettings("proxy", use="proxy", url="https://other/v1", key_env="PROXY_KEY")}


@pytest.mark.parametrize(
    ("text", "told"),
    [
        ('[agent.default]\nmodel = "proxy:a/b"', "only providers"),
        ('[provider.proxy]\nurll = "https://host/v1"', 'did you mean "url"?'),
        (f'[provider.proxy]\nkey = "{KEY}"', "key_env"),
    ],
)
def test_a_mistake_in_the_file_of_the_machine_names_that_file(home, text, told):
    (home / "providers.toml").write_text(text)

    with pytest.raises(SettingsError) as error:
        load("")
    assert str(home / "providers.toml") in str(error.value)
    assert told in str(error.value)
    assert KEY not in str(error.value)


def test_a_provider_that_is_added_works_in_every_run_and_its_key_is_shown_nowhere(home, providers):
    assert providers("add", "my-lab", "--url", "https://lab.example/v1") == (
        0,
        'Every run on this machine can use it. For its models, write "my-lab:MODEL" in minicomb.toml.\n',
    )

    expected = ProviderSettings("my-lab", use="proxy", url="https://lab.example/v1", key_env="MY_LAB_KEY")
    assert load(WRITER.format("my-lab")) == {"my-lab": expected}
    code, page = providers()
    assert (code, KEY in page) == (0, False)
    assert f"MY_LAB_KEY is in {home}/.env" in page
    assert "AI_GATEWAY_API_KEY is missing" in page
    assert KEY not in (home / "providers.toml").read_text()
    assert stat.S_IMODE((home / ".env").stat().st_mode) == 0o600


def test_the_key_nearest_to_the_run_wins_and_the_page_says_where_it_is(home, providers, monkeypatch):
    providers("add", "proxy", "--url", "http://localhost:9/v1", key="sk-of-the-machine")
    Path("nearest.py").write_text(
        "import os\nfrom minicomb import step\n\n@step\nasync def pipe(ws):\n"
        "    await ws.write('key', os.environ['PROXY_KEY'][::-1])\n"
    )

    def used(record: str) -> str:
        assert main(["run", "nearest.py:pipe", "--out", record]) == 0
        monkeypatch.delenv("PROXY_KEY")
        return Path(record, "results/item/key").read_text()[::-1]

    assert f"PROXY_KEY is in {home}/.env" in providers()[1]
    assert used("machine") == "sk-of-the-machine"
    Path(".env").write_text("PROXY_KEY=sk-of-the-folder")
    assert "PROXY_KEY is in .env" in providers()[1]
    assert used("folder") == "sk-of-the-folder"
    monkeypatch.setenv("PROXY_KEY", "sk-of-the-shell")
    assert "PROXY_KEY is in the environment" in providers()[1]
    assert used("shell") == "sk-of-the-shell"


def test_a_second_account_of_a_built_in_provider_has_a_key_of_its_own(home, providers):
    providers("add", "vercel", key="sk-the-first-one")
    assert not (home / "providers.toml").exists(), "a built-in one needs only its key"
    providers("add", "my-lab", "--use", "vercel", key="sk-the-second-one")

    keys = (home / ".env").read_text()
    assert ("sk-the-first-one" in keys, "sk-the-second-one" in keys) == (True, True)
    assert load(WRITER.format("my-lab"))["my-lab"].service == "vercel"


def test_adding_a_provider_again_changes_its_key_and_nothing_else(home, providers):
    (home / "providers.toml").write_text('# Mine.\n[provider.proxy]\nurl = "https://host/v1"\nkey_env = "PROXY_KEY"')
    (home / ".env").write_text("# Mine too.\nPROXY_KEY=old\nOTHER=kept")
    before = (home / "providers.toml").read_text()

    assert providers("add", "proxy")[0] == 0

    assert (home / "providers.toml").read_text() == before
    assert (home / ".env").read_text() == f"# Mine too.\nPROXY_KEY='{KEY}'\nOTHER=kept"
    providers("add", "bedrock", "--region", "eu-west-1")
    assert (home / "providers.toml").read_text() == f'{before}\n\n[provider.bedrock]\nregion = "eu-west-1"\n'


@pytest.mark.parametrize(
    ("arguments", "key", "told"),
    [
        (("remove", "proxy"), KEY, "only add"),
        (("add",), KEY, "NAME is missing"),
        (("--url", "https://host/v1"), KEY, "add NAME is missing"),
        (("add", "my lab", "--url", "https://host/v1"), KEY, "only letters"),
        (("add", "lab"), KEY, "it has no url"),
        (("add", "lab", "--url", "host"), KEY, "https://host/v1"),
        (("add", "vercel", "--url", "https://host/v1"), KEY, 'use = "proxy"'),
        (("add", "vercel"), "", "needs a key"),
        (("add", "vercel"), f"{KEY} x", "no key can have"),
        (("add", "proxy", "--url", "https://other/v1"), KEY, "already"),
        (("add", "open"), KEY, "add key_env in"),
    ],
)
def test_a_mistake_in_adding_a_provider_changes_nothing(home, providers, arguments, key, told):
    text = '[provider.proxy]\nurl = "https://host/v1"\nkey_env = "PROXY_KEY"\n[provider.open]\nurl = "http://open/v1"\n'
    (home / "providers.toml").write_text(text)

    code, page = providers(*arguments, key=key)

    assert (code, told in page, KEY in page) == (2, True, False), page
    assert [path.name for path in home.iterdir()] == ["providers.toml"]
    assert (home / "providers.toml").read_text() == text


def test_a_key_that_is_typed_does_not_show_in_the_terminal(home):
    ours, theirs = pty.openpty()
    code = "from minicomb.cli import main; main(['providers', 'add', 'vercel'])"
    command = [sys.executable, "-c", code]
    with subprocess.Popen(command, stdin=theirs, stdout=theirs, stderr=theirs, start_new_session=True) as process:
        shown = os.read(ours, 1000)
        os.write(ours, f"{KEY}\n".encode())
        process.wait(20)
        shown += os.read(ours, 1000)
    assert b"Key of vercel: " in shown
    assert KEY.encode() not in shown
    assert KEY in (home / ".env").read_text()


def test_the_record_says_what_each_provider_stood_for_and_a_run_finds_its_key(home, providers, service):
    providers("add", "proxy", "--url", service)
    Path("keeps.py").write_text("from minicomb import step\n\n@step\nasync def pipe(ws):\n    return 'done'\n")
    Path("minicomb.toml").write_text('[llm.judge]\nmodel = "proxy:small"\n')

    assert main(["run", "keeps.py:pipe", "--out", "june"]) == 0

    settings = json.loads(Path("june/run.json").read_text())["settings"]
    assert settings["providers"]["proxy"]["url"] == service
    assert KEY not in "".join(path.read_text() for path in Path("june").rglob("*.json*"))
