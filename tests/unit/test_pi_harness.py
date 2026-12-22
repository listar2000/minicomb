"""The `pi` harness with the real Pi, a local folder that stands for a sandbox, and a local service that stands for a
model.

Tests that need the `pi` command are skipped without it.
"""

import asyncio
import json
import os
import shutil
import tempfile
from collections.abc import AsyncIterator
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from minicomb import MinicombError, SettingsError, TransientError
from minicomb.plugins.endpoint import OpenAIEndpoint
from minicomb.plugins.harnesses import pi
from minicomb.plugins.harnesses.pi import PiHarness
from minicomb.protocols import ExecResult, HarnessChat, KeepsSession, SandboxSpec, TurnEvent, Usage
from minicomb.settings import AgentSettings
from tests.support.fakes import FakeSandbox

KEY = "sk-secret-0123456789"


class Service:
    """Gives its answers in order, one to each request, and keeps the requests."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.answers: list[bytes] = []
        self.requests: list[dict[str, Any]] = []

    def will(self, *answers: bytes) -> None:
        self.answers += answers

    async def answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode().lower()
        length = int(head.split("content-length: ")[1].split("\r\n")[0])
        self.requests.append(json.loads(await reader.readexactly(length)))
        writer.write(self.answers.pop(0))
        writer.close()

    def results(self) -> list[str]:
        """What the model was told about its tool calls, in the last request."""
        return [message["content"] for message in self.requests[-1]["messages"] if message["role"] == "tool"]

    def told(self) -> list[str]:
        """What the user has told the model, in the last request."""
        said = [message["content"] for message in self.requests[-1]["messages"] if message["role"] == "user"]
        return [part["text"] for parts in said for part in parts]


def says(text: str = "Done.", *, cost: float | None = 0.25, finish: str = "stop", **delta: Any) -> bytes:
    """An answer of 100 tokens to 1000 tokens."""
    usage = {"prompt_tokens": 1000, "completion_tokens": 100} | ({} if cost is None else {"cost": cost})
    choice = {"index": 0, "delta": {"role": "assistant", "content": text, **delta}, "finish_reason": finish}
    chunks = [{"id": "1", "choices": [choice]}, {"id": "1", "choices": [], "usage": usage}]
    body = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
    return f"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n{body}".encode()


def uses(tool: str, *, text: str = "", **arguments: Any) -> bytes:
    return uses_all((tool, arguments), text=text)


def uses_all(*uses: tuple[str, dict[str, Any]], text: str = "") -> bytes:
    calls = [
        {"index": index, "id": f"call_{index}", "function": {"name": tool, "arguments": json.dumps(arguments)}}
        for index, (tool, arguments) in enumerate(uses)
    ]
    return says(text, finish="tool_calls", tool_calls=calls)


def refuses(status: int, message: str) -> bytes:
    body = json.dumps({"error": {"message": message}})
    head = f"HTTP/1.1 {status} No\r\nContent-Type: application/json\r\nContent-Length: {len(body)}"
    return f"{head}\r\nConnection: close\r\n\r\n{body}".encode()


@pytest.fixture
async def service() -> AsyncIterator[Service]:
    if not shutil.which("pi"):
        pytest.skip("needs the `pi` command")
    server = await asyncio.start_server(lambda *streams: service.answer(*streams), "127.0.0.1", 0)
    service = Service(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1")
    yield service
    server.close()


@pytest.fixture
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeSandbox:
    """A sandbox whose root is `tmp_path`. What the harness itself keeps on this machine goes to `kept` in there."""
    for name in ("workspace", "root", "tmp", "kept"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "kept"))
    return FakeSandbox(SandboxSpec(), tmp_path)


@pytest.fixture
def processes(monkeypatch: pytest.MonkeyPatch) -> list[asyncio.subprocess.Process]:
    """Every process that the test starts: first Pi, then the commands in the sandbox."""
    started = []
    start = asyncio.create_subprocess_exec

    async def noted_start(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        started.append(await start(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", noted_start)
    return started


async def open_chat(sandbox: FakeSandbox, url: str, model: str = "some/model", **options: Any) -> HarnessChat:
    agent = AgentSettings("writer", model=model, options=options)
    return await harness(os.environ["PATH"]).open(sandbox, agent, OpenAIEndpoint(url, KEY))


@cache
def harness(path: str) -> PiHarness:
    """The harness for a `PATH`. Making one takes half a second, because it asks Pi for its version."""
    return PiHarness()


def install(folder: Path, monkeypatch: pytest.MonkeyPatch, script: str, version: str = "echo 1.7.0") -> None:
    """Put a script on the `PATH` that stands for Pi."""
    program = folder / "pi"
    program.write_text(f"#!/bin/bash\nif [ $1 = --version ]; then {version}; exit; fi\n{script}\n")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(folder), prepend=":")


def ignore(event: TurnEvent) -> None:
    pass


async def test_a_turn_reports_text_tools_and_what_each_request_spent(sandbox, service, tmp_path):
    (tmp_path / "workspace" / "birds").write_text("heron\nosprey\n")
    service.will(
        uses("bash", command="cat birds; echo oops >&2; echo end", text="Looking."), says("One heron.", cost=None)
    )
    events: list[TurnEvent] = []

    turn = await (await open_chat(sandbox, service.url)).turn("Count.", on_event=events.append)

    assert [event for event in events if event.kind != "usage"] == [
        TurnEvent("text", "Looking."),
        TurnEvent("tool", "bash: cat birds; echo oops >&2; echo end"),
        TurnEvent("text", "One heron."),
    ]
    spent = [event.usage for event in events if event.kind == "usage"]
    assert spent == [Usage(1000, 100, 0.25), Usage(1000, 100, None)]
    assert service.results() == ["heron\nosprey\noops\nend\n"]
    assert (turn.text, turn.usage) == ("One heron.", Usage(2000, 200, None)), "$0.25 would look like the whole cost"


async def test_a_request_has_the_agents_options_and_nothing_that_pi_would_add(sandbox, service, monkeypatch, tmp_path):
    (tmp_path / "AGENTS.md").write_text("Talk like a pirate.")
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path))
    service.will(says())

    # For a service at such an address, Pi turns reasoning off unless its own settings turn it on.
    chat = await open_chat(sandbox, service.url.replace("/v1", "/openrouter.ai/v1"), temperature=0, top_k=5)
    await chat.turn("Go.", on_event=ignore)

    [request] = service.requests
    assert request.keys() == {"model", "messages", "tools", "stream", "stream_options", "temperature", "top_k"}
    assert (request["model"], request["temperature"], request["top_k"]) == ("some/model", 0, 5)
    system = request["messages"][0]["content"]
    assert "/workspace" in system
    assert str(tmp_path) not in system, "no folder of this machine is in the sandbox"
    assert "pirate" not in system, "the user's own Pi is set up for other work"
    assert "PI_" not in system, "Pi's variables are not in the sandbox either"


async def test_the_tools_of_one_reply_run_one_after_the_other(sandbox, service):
    write = {"path": "birds", "content": "heron"}
    edit = {"path": "birds", "edits": [{"oldText": "heron", "newText": "osprey"}]}
    look = {"command": "cat birds", "timeout": 0}
    service.will(uses_all(("write", write), ("bash", look), ("edit", edit), ("bash", look)), says())

    await (await open_chat(sandbox, service.url)).turn("Go.", on_event=ignore)

    assert service.results()[1::2] == ["heron", "osprey"], "a timeout of 0 would stop the command at once"


async def test_the_model_gets_its_reasoning_back_with_the_results(sandbox, service):
    service.will(uses("bash", command="true"), says())
    service.answers[0] = service.answers[0].replace(b'"content": ""', b'"reasoning_content": "Herons wade."')

    await (await open_chat(sandbox, service.url)).turn("Go.", on_event=ignore)

    [asked] = [message for message in service.requests[-1]["messages"] if message["role"] == "assistant"]
    assert asked["reasoning_content"] == "Herons wade."


async def test_the_session_has_the_reasoning_the_commands_and_what_they_printed(sandbox, service):
    service.will(uses("bash", command="echo Heron"), says("One bird."))
    service.answers[0] = service.answers[0].replace(b'"content": ""', b'"reasoning_content": "Birds first."')
    chat = await open_chat(sandbox, service.url)
    assert isinstance(chat, KeepsSession)
    assert await chat.read_session() == []

    await chat.turn("List the birds.", on_event=ignore)

    blocks = [
        block
        for entry in await chat.read_session()
        if isinstance(content := entry.get("message", {}).get("content"), list)
        for block in content
    ]
    texts = [block.get("text") or block.get("thinking") or block["arguments"] for block in blocks]
    assert texts == ["List the birds.", "Birds first.", {"command": "echo Heron"}, "Heron\n", "One bird."]
    assert "Signature" not in str(blocks)


async def test_the_session_has_no_text_in_which_pi_changed_a_key(sandbox, service, tmp_path):
    lines = ["-----BEGIN KEY-----", "aGVyb25zIHdhZGU", "-----END KEY-----"]
    (tmp_path / "workspace" / "deploy.txt").write_text("\n".join(["Birds.", *lines]))
    service.will(uses("edit", path="deploy.txt", edits=[{"oldText": "Birds.", "newText": "Herons."}]), says())
    chat = await open_chat(sandbox, service.url)
    assert isinstance(chat, KeepsSession)

    await chat.turn("Edit it.", on_event=ignore)
    entries = await chat.read_session()
    (file,) = tmp_path.glob("kept/*/session.jsonl")
    with file.open("a") as saved:
        saved.write('{"type": "mess')

    assert (tmp_path / "workspace" / "deploy.txt").read_text().startswith("Herons.")
    assert lines[1] in file.read_text() and lines[1] not in str(entries)
    assert await chat.read_session() == entries, "Pi may be killed while it writes"


@pytest.mark.parametrize(("model", "marks"), [("anthropic/claude-haiku-5.5", 3), ("some/model", 0)])
async def test_only_requests_to_claude_mark_what_to_cache(sandbox, service, model, marks):
    service.will(says())

    await (await open_chat(sandbox, service.url, model)).turn("Go.", on_event=ignore)

    assert str(service.requests).count("'cache_control': {'type': 'ephemeral'}") == marks


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        ([refuses(503, "Overloaded")] * 4, TransientError),
        ([b""] * 4, TransientError),
        ([refuses(409, "Overbooked")], TransientError),
        ([refuses(403, "Overrun").replace(b"\r\n", b"\r\nRetry-After: 9\r\n", 1)], TransientError),
        ([refuses(402, "Overdrawn" + "!" * 5000)], MinicombError),
        ([says().replace(b"text/event-stream", b"text/html")], MinicombError),
    ],
    ids=["Pi tries again", "no answer", "the status may pass", "the service says when", "will not pass", "a web page"],
)
async def test_a_turn_that_fails_is_forgotten(sandbox, service, tmp_path, answers, expected):
    chat = await open_chat(sandbox, service.url)
    [own] = (tmp_path / "kept").iterdir()
    (own / "agent").mkdir()
    (own / "agent" / "settings.json").write_text('{"retry": {"baseDelayMs": 1}}')
    service.will(says(), *answers, says())
    await chat.turn("Remember the heron.", on_event=ignore)

    with pytest.raises(MinicombError, match=r"Over|Connection error|is the url right") as raised:
        await chat.turn("List the birds.", on_event=ignore)
    await chat.turn("Only the waders.", on_event=ignore)

    assert type(raised.value) is expected
    assert len(str(raised.value)) < 1100, "some services answer with a whole web page"
    assert not service.answers, "Pi sends a request again before it gives the whole turn up"
    assert service.told() == ["Remember the heron.", "Only the waders."]


async def test_a_cancelled_turn_ends_its_command_and_is_remembered(sandbox, service, processes, tmp_path):
    service.will(uses("bash", command="touch started; sleep 20"), says())
    chat = await open_chat(sandbox, service.url)
    turn = asyncio.create_task(chat.turn("List the birds.", on_event=ignore))
    while not (tmp_path / "workspace" / "started").exists():
        await asyncio.sleep(0.01)

    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn

    assert [process.returncode for process in processes] == [0, -9], "Pi exits by itself once it has saved the turn"
    await chat.turn("Only the waders.", on_event=ignore)
    assert service.told() == ["List the birds.", "Only the waders."]
    assert service.results() == ["Command aborted"]


async def test_an_error_of_the_sandbox_comes_out_as_it_is(sandbox, service, monkeypatch, processes):
    async def fail(command: str, **_: Any) -> ExecResult:
        raise TransientError("the sandbox has ended")

    monkeypatch.setattr(sandbox, "exec", fail)
    service.will(uses("bash", command="ls"))
    chat = await open_chat(sandbox, service.url)

    with pytest.raises(TransientError, match="the sandbox has ended"):
        await chat.turn("Go.", on_event=ignore)

    assert processes[0].returncode is not None


async def test_a_conversation_that_is_too_long_is_summed_up(sandbox, service, tmp_path):
    (tmp_path / "workspace" / "birds").write_text(f"{'heron ' * 20}\n" * 2000)
    too_long = (
        "This model's maximum context length is 1048576 tokens. However, your messages resulted in 1300030 tokens."
    )
    looks = [uses("read", path="birds", offset=line) for line in (1, 500, 1000)]
    # Pi does not know how much the model takes, so it must not sum up before the service refuses.
    looks = [look.replace(b'"prompt_tokens": 1000', b'"prompt_tokens": 9000000') for look in looks]
    service.will(*looks, refuses(400, too_long), says("The user counts herons."), says("There are 40000."))
    spent: list[TurnEvent] = []

    turn = await (await open_chat(sandbox, service.url)).turn("Count.", on_event=spent.append)

    assert turn.text == "There are 40000."
    assert "The user counts herons." in str(service.requests[-1]["messages"])
    assert len(str(service.requests[-1])) < len(str(service.requests[-3])) / 2
    assert turn.usage == Usage(27_002_000, 500, 1.25), "the summary costs something too, and a refused request nothing"


@pytest.mark.parametrize(
    ("path", "place"),
    [
        ('it\'s a "$HOME" `file`.txt', 'workspace/it\'s a "$HOME" `file`.txt'),
        ("deep/-né \n.txt", "workspace/deep/-né \n.txt"),
        ("~/note.txt", "root/note.txt"),
    ],
)
async def test_files_keep_their_names_and_content(sandbox, service, monkeypatch, tmp_path, path, place):
    monkeypatch.setenv("HOME", "/home/of/this/machine")
    content = "\ufeffone\r\n'two' $(three) \\ \0 \U0001f327\n\n"
    service.will(
        uses("write", path=path, content=content + "\ud83c"),
        uses("edit", path=path, edits=[{"oldText": "'two'", "newText": "'2'"}]),
        uses("read", path=path),
        says(),
    )

    await (await open_chat(sandbox, service.url)).turn("Go.", on_event=ignore)

    expected = content.replace("two", "2") + "\ufffd"
    assert (tmp_path / place).read_bytes().decode() == expected
    assert service.results()[-1] == expected


async def test_the_whole_of_a_long_output_is_in_the_file_that_the_model_is_told_of(sandbox, service, tmp_path):
    service.will(uses("bash", command="seq 30000; sleep 20", timeout=0.5), says())

    chat = await open_chat(sandbox, service.url)
    await chat.turn("Count.", on_event=ignore)
    await chat.close()

    [told] = service.results()
    assert "ran out of time" in told
    assert len(told) < 60_000
    path = told.split("Full output: ")[1].split("]")[0]
    assert (tmp_path / path.lstrip("/")).read_text().startswith("1\n2\n3\n")
    assert not Path(path).exists(), "Pi's own copy on this machine is gone"


async def test_huge_files_and_outputs_do_not_come_whole(sandbox, service, tmp_path):
    with (tmp_path / "workspace" / "birds").open("wb") as birds:
        birds.truncate(20_000_000)
    service.will(uses("read", path="birds"), uses("bash", command="seq 3000000"), says())

    await (await open_chat(sandbox, service.url)).turn("Count.", on_event=ignore)

    refused, told = service.results()
    assert "longer than 10000000 bytes" in refused
    assert "\n3000000\n" in told
    assert "the count of lines is too low" in told
    whole = (tmp_path / told.split("Full output: ")[1].split("]")[0].lstrip("/")).read_text()
    assert whole.startswith("1\n2\n")
    assert "2888896 characters are cut out here" in whole


@pytest.mark.parametrize(
    ("tool", "arguments", "reason"),
    [
        ("bash", {"command": "echo one\0two"}, "NUL character"),
        ("bash", {"command": "echo \ud800"}, "half of a surrogate pair"),
        ("read", {"path": "one\0two"}, "NUL character"),
        ("read", {"path": "."}, "Is a directory"),
    ],
)
async def test_the_model_is_told_about_a_call_that_cannot_run(sandbox, service, tool, arguments, reason):
    service.will(uses(tool, **arguments), says())

    await (await open_chat(sandbox, service.url)).turn("Go.", on_event=ignore)

    assert reason in service.results()[0]


async def test_a_reply_that_reached_the_output_limit_is_an_error(sandbox, service):
    service.will(says("There are", finish="length"))

    with pytest.raises(MinicombError, match="output limit"):
        await (await open_chat(sandbox, service.url)).turn("Count.", on_event=ignore)


async def test_the_key_is_neither_in_the_sandbox_nor_in_an_error(sandbox, service, monkeypatch):
    monkeypatch.setenv("MODEL_KEY", KEY)
    service.will(uses("bash", command="env"), refuses(401, f"No bird {'y' * 965}{KEY}"))

    with pytest.raises(MinicombError, match=r"yyy\[secret\]"):  # Not cut before it is hidden.
        await (await open_chat(sandbox, service.url)).turn("Go.", on_event=ignore)

    assert "HOME=" in service.results()[0]
    assert KEY not in str(service.requests)


@pytest.mark.parametrize(("end", "expected"), [("kill -KILL $$", TransientError), ("exit 1", MinicombError)])
async def test_an_early_end_of_pi_stops_its_command_and_says_why(sandbox, monkeypatch, tmp_path, end, expected):
    asks = {"type": "extension_ui_request", "method": "input", "id": "1", "placeholder": '{"command": "sleep 60"}'}
    script = f"""
        echo '{json.dumps(asks)}'
        printf '{{"type": "mess'
        echo "No place for ${{MINICOMB_KEY}}{"y" * 990}" >&2
        {end}
    """
    install(tmp_path, monkeypatch, script)

    with pytest.raises(MinicombError, match=r"Pi broke off.*yyy") as raised:
        await (await open_chat(sandbox, "https://birds.example/v1")).turn("Go.", on_event=ignore)

    assert type(raised.value) is expected
    assert "0123" not in str(raised.value), "the key was cut before it was hidden"


async def test_pi_is_killed_when_it_reports_an_error_and_does_not_exit(sandbox, monkeypatch, tmp_path, processes):
    monkeypatch.setattr(pi, "STOP_LIMIT_S", 0.1)
    install(
        tmp_path, monkeypatch, """echo '{"type": "response", "error": "No such bird"}'; while true; do sleep 60; done"""
    )

    with pytest.raises(MinicombError, match="No such bird"):
        await (await open_chat(sandbox, "https://birds.example/v1")).turn("Go.", on_event=ignore)

    assert processes[0].returncode == -9


@pytest.mark.parametrize("version", ["echo 1.6.1", "echo What?", "echo 1.7.0; exit 1", "echo No Node >&2"])
def test_a_pi_that_is_too_old_or_broken_is_refused_before_it_runs(monkeypatch, tmp_path, version):
    install(tmp_path, monkeypatch, "", version)

    with pytest.raises(SettingsError, match=r"1\.7 or newer.*npm install"):
        PiHarness()


def test_without_the_pi_command_the_error_says_how_to_install_it(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(SettingsError, match="npm install"):
        PiHarness()
