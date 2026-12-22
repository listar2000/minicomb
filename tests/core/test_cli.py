"""The command line, from the arguments to the exit code, in a project folder that each test writes."""

import itertools
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from minicomb import TransientError
from minicomb.cli import main
from minicomb.record import open_record
from tests.support.world import KEY, KEY_ENV, write_files

ROOT = Path(__file__).parents[2]
OTHER_KEY_ENV = "MINICOMB_OTHER_TEST_KEY"

SETTINGS = f"""
[run]
retry_wait_s = 0

[endpoint.default]
use = "tests.support.fakes:FakeEndpoint"
url = "http://fake.invalid"
key_env = "{KEY_ENV}"

[endpoint.other]
use = "tests.support.fakes:FakeEndpoint"
url = "http://other.invalid"
key_env = "{OTHER_KEY_ENV}"
options = {{ region = "eu" }}

[sandbox.default]
use = "tests.support.fakes:FakeSandboxProvider"

[agent.default]
harness = "tests.support.fakes:FakeHarness"
model = "some/model"

[llm.editor]
model = "editor/1"

[llm.judge]
model = "judge/1"
endpoint = "other"
"""

IMPORTS = '''
import asyncio
from pathlib import Path
from minicomb import LLM, Agent, Reject, check, step, verify

def note(text):
    """Leave a trace outside the workspace, so that the test can count calls."""
    with open("calls.log", "a") as log:
        print(text, file=log)
'''


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch, world) -> Path:
    """The current folder, with settings whose plug-ins follow the test's `world`."""
    folder = tmp_path / "project"
    write_files(folder, {"minicomb.toml": SETTINGS})
    monkeypatch.chdir(folder)
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setenv(OTHER_KEY_ENV, "sk-other-9876543210")
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    return folder


numbers = itertools.count()


def pipeline(source: str) -> str:
    """Save a pipeline and return its reference. Each has a new file name, since all tests share one process."""
    name = f"pipeline_{next(numbers)}"
    Path(f"{name}.py").write_text(IMPORTS + source)
    return f"{name}.py:pipe"


def items(*ids: str) -> None:
    """Make items whose `name.txt` holds their ID."""
    write_files(Path("items"), {f"{id}/name.txt": id for id in ids})


def calls() -> list[str]:
    log = Path("calls.log")
    return sorted(log.read_text().split()) if log.exists() else []


def minicomb(*arguments: str) -> int | str | None:
    """Run a command in this process. A command may return its exit code or, like `argparse`, raise it."""
    try:
        return main(arguments)
    except SystemExit as exit:
        return exit.code


def start(*arguments: str) -> subprocess.Popen[str]:
    """Run a command in a process of its own."""
    return subprocess.Popen(
        [sys.executable, "-c", "from minicomb.cli import entry; entry()", *arguments],
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def wait_for_start(run: subprocess.Popen[str]) -> None:
    """Wait until the pipeline of a run in another process has begun."""
    limit = time.monotonic() + 10
    while calls() != ["started"]:
        assert run.poll() is None, f"the run ended before it began:\n{run.communicate()[0]}"
        assert time.monotonic() < limit, "it took too long"
        time.sleep(0.02)


def test_run_does_each_item_with_the_pipelines_arguments_and_keeps_the_results():
    items("a", "b")
    pipe = pipeline("""
@step(needs="name.txt", makes="brief.md")
async def pipe(ws, tone="plain", times=1):
    ws.write("brief.md", f"{tone} {ws.read('name.txt')}." * times)
    return {"times": times}
""")

    code = minicomb(
        "run", pipe, "items", "--out", "runs/june", "--set", "pipeline.tone=dry", "--set", "pipeline.times=2"
    )

    assert code == 0
    record = open_record(Path("runs/june"))
    assert [record.item(id).workspace.read("brief.md") for id in ("a", "b")] == ["dry a.dry a.", "dry b.dry b."]
    assert record.item("a").value == {"times": 2}
    assert not Path("items/a/brief.md").exists(), "the items are never changed"

    alone = pipeline("""
@step
async def pipe(ws):
    return ws.files()
""")
    assert minicomb("run", alone, "--out", "runs/alone") == 0
    assert open_record(Path("runs/alone")).item("item").value == []


def test_a_mistake_gives_exit_code_2_and_is_named_before_anything_starts(capsys):
    items("a")
    pipe = pipeline("""
@step
async def pipe(ws, tone="plain"):
    note("started")
""")
    file = pipe.partition(":")[0]
    run = ("run", pipe, "items", "--out", "june")

    for arguments, named in (
        (("run", "nowhere.py:pipe", "items", "--out", "june"), "nowhere.py"),
        (("run", f"{file}:no_such_step", "items", "--out", "june"), "no_such_step"),
        (("run", f"{file}:asyncio", "items", "--out", "june"), "asyncio"),
        (("run", pipe, "no-items", "--out", "june"), "no-items"),
        ((*run, "--settings", "nowhere.toml"), "nowhere.toml"),
        ((*run, "--set", "run.at_onse=2"), "at_onse"),
        ((*run, "--set", "pipeline.tonne=dry"), "tonne"),
        ((*run, "--set", "sandbox.default.use=dokcer"), "dokcer"),
        ((*run, "--set", "endpoint.other.key_env=NO_SUCH_KEY"), "NO_SUCH_KEY"),
        ((*run, "--only", "nobody"), "nobody"),
        ((*run, "--redo", "no_step"), "no_step"),
        ((*run, "--agian", "rejected"), "--agian"),
        (("watch", "no-record"), "no-record"),
        (("show", "no-record"), "no-record"),
    ):
        assert minicomb(*arguments) == 2, arguments
        captured = capsys.readouterr()
        assert named in captured.out + captured.err, arguments
        assert "Traceback" not in captured.err

    assert calls() == []


def test_the_same_command_resumes_and_rejected_items_run_again_only_when_asked():
    items("good", "bad", "broken")
    pipe = pipeline("""
@step
async def pipe(ws):
    name = ws.read("name.txt")
    note(name)
    if name == "bad" and not Path("fixed").exists():
        raise Reject("nothing to cite")
    if name == "broken" and not Path("fixed").exists():
        raise KeyError("region")
""")
    command = ("run", pipe, "items", "--out", "june")

    assert minicomb(*command) == 1
    assert calls() == ["bad", "broken", "good"]

    Path("fixed").touch()
    assert minicomb(*command) == 1, "one item is still rejected"
    assert calls() == ["bad", "broken", "broken", "good"]

    assert minicomb(*command, "--again", "rejected") == 0
    assert calls() == ["bad", "bad", "broken", "broken", "good"]


def test_only_runs_the_items_it_names():
    items("a", "b", "c")
    pipe = pipeline("""
@step
async def pipe(ws):
    note(ws.read("name.txt"))
    if ws.read("name.txt") == "b":
        raise Reject("nothing to cite")
""")
    command = ("run", pipe, "items", "--out", "june")

    assert minicomb(*command, "--only", "a", "--only", "c") == 0
    assert calls() == ["a", "c"]

    assert minicomb(*command) == 1
    assert calls() == ["a", "b", "c"]
    assert minicomb(*command, "--only", "a") == 0, "only the items it names count"
    assert minicomb("watch", "june") == 0, "it ends as the run did"


def test_redo_repeats_the_saved_calls_of_the_step_it_names():
    pipe = pipeline("""
@step
async def first(ws):
    note("first")

@step
async def second(ws):
    note("second")

@step
async def pipe(ws):
    await first(ws)
    await second(ws)
    if not Path("fixed").exists():
        raise RuntimeError("not yet")
""")

    assert minicomb("run", pipe, "--out", "june") == 1
    assert minicomb("run", pipe, "--out", "june") == 1
    assert calls() == ["first", "second"], "saved calls are reused"

    Path("fixed").touch()
    assert minicomb("run", pipe, "--out", "june", "--redo", "second") == 0
    assert calls() == ["first", "second", "second"]


def test_dry_checks_everything_and_starts_nothing(world, monkeypatch, capsys):
    items("s3-lifecycle", "sqs-replay")
    pipe = pipeline("""
@step
async def pipe(ws):
    note("started")
""")
    command = ("run", pipe, "items", "--dry", "--out", "june")

    assert minicomb("run", pipe, "items", "--dry") == 0
    assert minicomb(*command, "--at-once", "7") == 0
    ready = capsys.readouterr().out
    for part in ("pipe", "s3-lifecycle", "sqs-replay"):
        assert part in ready
    assert re.search(r"at_once\W+7\b", ready)

    monkeypatch.delenv(OTHER_KEY_ENV)
    assert minicomb(*command) == 2
    captured = capsys.readouterr()
    assert OTHER_KEY_ENV in captured.out + captured.err

    for secret in (KEY, "sk-other-9876543210"):
        assert secret not in ready + captured.out + captured.err
    assert calls() == []
    assert world.sandboxes == []
    assert not Path("june").exists()


def test_without_a_terminal_run_prints_a_plain_line_for_each_change(world, capsys):
    items("s3-lifecycle")
    pipe = pipeline("""
@step
async def draft(ws):
    await Agent("writer").work(ws, "Write brief.md.", makes="brief.md")

@step
async def pipe(ws):
    await draft(ws)
""")
    errors = [TransientError("endpoint overloaded")]

    def writer(turn):
        if errors:
            raise errors.pop()
        if turn.number == 2:
            turn.write("brief.md", "Rain.")

    world.agent("writer", writer)

    assert minicomb("run", pipe, "items", "--out", "june") == 0

    output = capsys.readouterr().out
    assert "\x1b" not in output, "no colours and no moving of the cursor"
    lines = [line for line in output.splitlines() if "s3-lifecycle" in line]
    for change in (
        r"\brunning\b",
        r"\bdraft\b",
        r"attempt\W*1\b",
        "endpoint overloaded",
        r"attempt\W*2\b",
        r"\bdone\b",
    ):
        assert any(re.search(change, line) for line in lines), f"no line says {change} in:\n{output}"


WAITING = """
@step
async def pipe(ws):
    note("started")
    while not Path("gate").exists():
        await asyncio.sleep(0.02)
"""


def test_watch_follows_a_run_from_another_terminal_until_it_ends():
    items("s3-lifecycle")
    run = start("run", pipeline(WAITING), "items", "--out", "june")
    try:
        wait_for_start(run)
        watch = start("watch", "june")
        try:
            assert watch.stdout
            shown = ""
            while "s3-lifecycle" not in shown:
                line = watch.stdout.readline()
                assert line, f"watch ended before the run did:\n{shown}"
                shown += line
            Path("gate").touch()
            shown += watch.communicate(timeout=10)[0]
            assert watch.returncode == 0
            assert re.search(r"\bdone\b", shown)
        finally:
            watch.kill()
        assert run.wait(timeout=10) == 0
    finally:
        run.kill()


def test_ctrl_c_stops_a_run_that_can_then_be_resumed():
    items("a")
    pipe = pipeline(WAITING)
    run = start("run", pipe, "items", "--out", "june")
    try:
        wait_for_start(run)
        run.send_signal(signal.SIGINT)
        output = run.communicate(timeout=10)[0]
    finally:
        run.kill()

    assert run.returncode != 0
    assert "Traceback" not in output
    assert not open_record(Path("june")).live

    Path("gate").touch()
    assert minicomb("run", pipe, "items", "--out", "june") == 0
    assert calls() == ["started", "started"]


def test_show_tells_how_the_run_and_each_item_went(capsys):
    items("rfc-9110", "s3-lifecycle")
    pipe = pipeline("""
@check
def cites_an_rfc(ws):
    if "rfc" not in ws.read("name.txt"):
        yield "brief.md never cites an RFC"

@step
async def draft(ws):
    ws.write("brief.md", "Rain.")

@step
async def pipe(ws):
    await draft(ws)
    (await verify(ws, [cites_an_rfc])).require()
    return {"words": 271}
""")
    assert minicomb("run", pipe, "items", "--out", "june") == 1
    capsys.readouterr()

    def shown(*arguments: str) -> str:
        assert minicomb("show", "june", *arguments) == 0
        return capsys.readouterr().out

    run = shown()
    assert re.search(r"\b1 done\b", run)
    assert re.search(r"\b1 rejected\b", run)
    assert "s3-lifecycle" in run

    done = shown("rfc-9110")
    for part in ("done", "draft", "271", "june/items/rfc-9110"):
        assert part in done

    rejected = shown("s3-lifecycle")
    for part in ("rejected", "draft", "brief.md never cites an RFC", "june/items/s3-lifecycle"):
        assert part in rejected

    assert minicomb("watch", "june") == 1, "the run has ended, and one item is not done"
    capsys.readouterr()
    assert minicomb("show", "june", "nobody") == 2
    captured = capsys.readouterr()
    assert "rfc-9110" in captured.out + captured.err, "it names the items there are"


def test_keys_are_read_from_the_env_file_beside_the_settings_and_real_variables_win(world, monkeypatch):
    monkeypatch.delenv(KEY_ENV)
    monkeypatch.setenv(OTHER_KEY_ENV, "from-the-environment")
    write_files(
        Path("conf"),
        {"minicomb.toml": SETTINGS, ".env": f"{KEY_ENV}=from-the-file\n{OTHER_KEY_ENV}=also-from-the-file\n"},
    )
    world.llm("editor", ["Yes."])
    world.llm("judge", ["No."])
    pipe = pipeline("""
@step
async def pipe(ws):
    return [await LLM("editor").ask("Is it clear?"), await LLM("judge").ask("Is it long?")]
""")

    assert minicomb("run", pipe, "--out", "june", "--settings", "conf/minicomb.toml") == 0

    assert open_record(Path("june")).item("item").value == ["Yes.", "No."]
    given = {endpoint.key: endpoint.options for endpoint in world.endpoints}
    assert given == {"from-the-file": {}, "from-the-environment": {"region": "eu"}}
