"""The command line, from the arguments to the exit code, in a project folder that each test writes."""

import itertools
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from minicomb import TransientError
from minicomb.cli import commands, main
from minicomb.engine.record import open_record
from tests.support.world import KEY, KEY_ENV, read_files, write_files

ROOT = Path(__file__).parents[2]
OTHER_KEY_ENV = "MINICOMB_OTHER_TEST_KEY"

SETTINGS = f"""
[run]
retry_wait_s = 0

[provider.fake]
use = "tests.support.fakes:FakeEndpoint"
url = "http://fake.invalid"
key_env = "{KEY_ENV}"

[provider.other]
use = "tests.support.fakes:FakeEndpoint"
url = "http://other.invalid"
key_env = "{OTHER_KEY_ENV}"
options = {{ region = "eu" }}

[sandbox.default]
use = "tests.support.fakes:FakeSandboxProvider"

[agent.default]
harness = "tests.support.fakes:FakeHarness"
model = "fake:writer/1"

[llm.editor]
model = "fake:editor/1"

[llm.judge]
model = "other:judge/1"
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


def items(*ids: str) -> list[str]:
    """Make folders whose `name.txt` holds their name, and return what one types to give each as an item."""
    write_files(Path("items"), {f"{id}/name.txt": id for id in ids})
    return [f"items/{id}" for id in ids]


def calls() -> list[str]:
    log = Path("calls.log")
    return sorted(log.read_text().split()) if log.exists() else []


def minicomb(*arguments: str) -> int | str | None:
    """Run a command in this process. A command may return its exit code or, like `argparse`, raise it."""
    try:
        return main(arguments)
    except SystemExit as exit:
        return exit.code


WITH_A_WORLD = """
from pathlib import Path
from minicomb.cli import entry
from tests.support.world import World
World(Path())
entry()
"""


def start(*arguments: str) -> subprocess.Popen[str]:
    """Run a command in a process of its own."""
    return subprocess.Popen(
        [sys.executable, "-c", WITH_A_WORLD, *arguments],
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def wait_for_start(run: subprocess.Popen[str]) -> None:
    """Wait until the pipeline of a run in another process has begun."""
    wait_for_calls(run, ["started"])


def wait_for_calls(run: subprocess.Popen[str], made: list[str]) -> None:
    limit = time.monotonic() + 10
    while calls() != made:
        assert run.poll() is None, f"the run ended before it began:\n{run.communicate()[0]}"
        assert time.monotonic() < limit, "it took too long"
        time.sleep(0.02)


def test_run_does_each_item_with_the_pipelines_arguments_and_keeps_the_output():
    given = items("a", "b")
    pipe = pipeline("""
@step(writes="page.md")
async def pipe(ws, tone="plain", times=1):
    await ws.write("page.md", f"{tone} {await ws.read('input/name.txt')}." * times)
    return {"times": times}
""")

    code = minicomb(
        "run", pipe, *given, "--out", "runs/june", "--set", "pipeline.tone=dry", "--set", "pipeline.times=2"
    )

    assert code == 0
    record = open_record(Path("runs/june"))
    pages = [read_files(record.folders(id)["output"]) for id in ("a", "b")]
    assert pages == [{"page.md": "dry a.dry a."}, {"page.md": "dry b.dry b."}]
    assert record.item("a").ended["value"] == {"times": 2}
    assert not Path("items/a/page.md").exists(), "the items are never changed"

    alone = pipeline("""
@step
async def pipe(ws):
    return await ws.files()
""")
    assert minicomb("run", alone, "--out", "runs/alone") == 0
    assert open_record(Path("runs/alone")).item("item").ended["value"] == []


def test_what_was_typed_becomes_an_input_file_that_the_record_keeps_with_the_inputs(capsys):
    Path("trips").mkdir()
    Path("trips/lisbon.txt").write_text("Castle")
    pipe = pipeline("""
@step(input="stops.txt")
async def pipe(ws, prompt):
    return f"{prompt}: {await ws.read('stops.txt')}, {await ws.files()}"
""")
    typed = ["-p", f"Two days, {KEY}", "trips/lisbon.txt"]
    capsys.readouterr()
    assert minicomb("run", pipe, *typed, "--dry") == 0
    planned = json.loads(capsys.readouterr().out)
    assert planned == {"items": [{"prompt": "Two days, [secret]", "file": str(Path("trips/lisbon.txt").absolute())}]}
    Path(f"trips/{KEY}.txt").touch()
    for given, told in (
        ([f"{KEY}.txt"], "there is no file or folder [secret].txt"),
        ([f"trips/{KEY}.txt"], "cannot be kept"),
        (["-i", f"{KEY}.json", "-i", "inputs.json"], "more than once"),
    ):
        assert minicomb("run", pipe, "-p", "Two days", *given, "--dry") == 2
        said = capsys.readouterr()
        assert told in said.err
        assert KEY not in said.out + said.err

    def returned(record: str) -> list[object]:
        return [item.ended["value"] for item in open_record(Path(record)).state().items.values()]

    assert minicomb("run", pipe, *typed, "--out", "june") == 0
    assert returned("june") == ["Two days, [secret]: Castle, ['stops.txt']"]
    assert not [name for name, text in read_files(Path("june")).items() if KEY in text]
    shutil.rmtree("trips")
    assert minicomb("run", pipe, "-i", "june/input.json", "--out", "july") == 0
    assert returned("july") == returned("june")


def test_a_mistake_gives_exit_code_2_and_is_named_before_anything_starts(capsys):
    given = items("a")
    pipe = pipeline("""
@step
async def pipe(ws, tone="plain"):
    note("started")
""")
    file = pipe.partition(":")[0]
    run = ("run", pipe, *given, "--out", "june")

    for arguments, named in (
        (("run", "nowhere.py:pipe", *given, "--out", "june"), "nowhere.py"),
        (("run", f"{file}:no_such_step", *given, "--out", "june"), "no_such_step"),
        (("run", f"{file}:asyncio", *given, "--out", "june"), "asyncio"),
        (("run", pipe, "no-items", "--out", "june"), "no-items"),
        ((*run, "-p", "Rain"), "takes no prompt"),
        ((*run, "--set", "pipeline.prompt=Rain"), "belongs to an item"),
        ((*run, "--settings", "nowhere.toml"), "nowhere.toml"),
        ((*run, "--set", "run.at_onse=2"), "at_onse"),
        ((*run, "--set", "pipeline.tonne=dry"), "tonne"),
        ((*run, "--set", "sandbox.default.use=dokcer"), "dokcer"),
        ((*run, "--set", "provider.other.key_env=NO_SUCH_KEY"), "NO_SUCH_KEY"),
        ((*run, "--sett", "run.attempts=5"), "--sett"),
        (("resume", "no-record"), "no-record"),
        (("watch", "no-record"), "no-record"),
        (("show", "no-record"), "no-record"),
    ):
        assert minicomb(*arguments) == 2, arguments
        captured = capsys.readouterr()
        assert named in captured.out + captured.err, arguments
        assert "Traceback" not in captured.err

    assert calls() == []

    assert minicomb(*run) == 0
    before = read_files(Path("june"))
    for arguments, named in (
        (run, "minicomb resume june"),
        ((*run, "--dry"), "minicomb resume june"),
        (("resume", "june", "nobody"), "nobody"),
        (("resume", "june", "--redo", "no_step"), "no_step"),
        (("resume", "june", "--redo", "pipe", "--set", "pipeline.tonne=dry"), "tonne"),
    ):
        assert minicomb(*arguments) == 2, arguments
        assert named in capsys.readouterr().err, arguments
    assert read_files(Path("june")) == before


def test_resume_goes_on_with_what_is_left_and_rejected_items_run_again_only_when_asked():
    given = items("good", "bad", "broken")
    pipe = pipeline("""
@step
async def pipe(ws):
    name = await ws.read("input/name.txt")
    note(name)
    if name == "bad" and not Path("fixed").exists():
        raise Reject("the topic is taken")
    if name == "broken" and not Path("fixed").exists():
        raise KeyError("habitat")
""")
    command = ("run", pipe, *given, "--out", "june")

    assert minicomb(*command) == 1
    assert calls() == ["bad", "broken", "good"]
    assert minicomb("resume", "june") == 1, "one item failed again"
    assert calls() == ["bad", "broken", "broken", "good"]

    Path("fixed").touch()
    assert minicomb("resume", "june") == 0, "only the items that it goes on with count"
    assert minicomb("resume", "june") == 0, "and there is none left"
    assert calls() == ["bad", "broken", "broken", "broken", "good"]
    assert minicomb("watch", "june") == 1, "one item is still rejected"

    assert minicomb("resume", "june", "--rejected") == 0
    assert calls() == ["bad", "bad", "broken", "broken", "broken", "good"]


def test_resume_finishes_a_killed_run_from_the_record_alone_also_one_item_of_it():
    given = items("a", "b", "c")
    pipe = pipeline("""
@step
async def look(ws):
    note("looked-at-" + await ws.read("input/name.txt"))

@step(writes="page.md")
async def pipe(ws, tone):
    await look(ws)
    while not Path("go-on").exists():
        await asyncio.sleep(0.02)
    await ws.write("page.md", f"{tone} {await ws.read('input/name.txt')}")
""")
    looked = ["looked-at-a", "looked-at-b", "looked-at-c"]
    run = start("run", pipe, *given, "--out", "june", "--set", "pipeline.tone=dry")
    try:
        wait_for_calls(run, looked)
        while not all(item.kept.calls for item in open_record(Path("june")).state().items.values()):
            time.sleep(0.02)
    finally:
        run.kill()
        run.wait()
    shutil.rmtree("items")
    Path("go-on").touch()

    def pages() -> dict[str, str]:
        return {path.parts[2]: path.read_text() for path in Path("june").glob("items/*/output/page.md")}

    assert minicomb("resume", "june", "a") == 0
    assert pages() == {"a": "dry a"}
    assert minicomb("resume", "june") == 0
    assert pages() == {"a": "dry a", "b": "dry b", "c": "dry c"}
    assert calls() == looked, "no finished call is made again"


def test_export_copies_the_output_of_each_item_that_is_done_and_changes_nothing_that_is_there(capsys):
    items("heron", "owl", "wren")
    entries = [{"folder": "items/heron", "output": "guide"}, {"folder": "items/owl"}, {"folder": "items/wren"}]
    Path("inputs.json").write_text(json.dumps({"items": entries}))
    pipe = pipeline("""
@step(writes=["page.md", "photos/"])
async def pipe(ws):
    name = await ws.read("input/name.txt")
    if name == "wren":
        raise Reject("nobody has seen one")
    await ws.write("page.md", name)
    await ws.write("photos/1.txt", "A photo.")
    await ws.write("scrap.md", "Not for others.")
""")
    assert minicomb("run", pipe, "-i", "inputs.json", "--out", "june") == 1
    heron, owl = ({"page.md": name, "photos/1.txt": "A photo."} for name in ("heron", "owl"))
    whole = {f"guide/{name}": text for name, text in heron.items()} | {f"owl/{n}": text for n, text in owl.items()}
    capsys.readouterr()

    assert minicomb("export", "june", "--to", "out/all") == 0
    assert read_files(Path("out")) == {f"all/{name}": text for name, text in whole.items()}
    assert capsys.readouterr().out.splitlines() == [
        "2 outputs are in out/all/, each in a folder of its own.",
        "1 rejected item has none.",
    ]

    assert minicomb("export", "june", "heron", "--to", "one") == 0
    assert read_files(Path("one")) == {f"guide/{name}": text for name, text in heron.items()}
    assert "one/guide/" in capsys.readouterr().out

    write_files(Path("mine"), {"owl": "My notes on owls."})
    for command, problem in (
        (["june", "--to", "mine"], "mine/owl is there already; choose another --to"),
        (["june", "wren", "--to", "new"], "wren is rejected, and only an item that is done has an output"),
        (["june", "--to", "june/items"], "june/items is in the record"),
        (["june", "--version", "3f2a91c", "--to", "new"], "--version goes with an ITEM"),
    ):
        assert minicomb("export", *command) == 2
        assert problem in capsys.readouterr().err
    assert read_files(Path("mine")) == {"owl": "My notes on owls."}, "all of it is copied, or nothing"
    assert not Path("new").exists()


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
    assert minicomb("resume", "june") == 1
    assert calls() == ["first", "second"], "saved calls are reused"

    Path("fixed").touch()
    assert minicomb("resume", "june", "--redo", "second") == 0
    assert calls() == ["first", "second", "second"]


def test_dry_checks_everything_and_starts_nothing(world, monkeypatch, capsys):
    given = items("otter", "kestrel")
    pipe = pipeline("""
@step
async def pipe(ws):
    note("started")
""")
    command = ("run", pipe, *given, "--dry", "--out", "june")

    assert minicomb("run", pipe, *given, "--dry") == 0
    assert minicomb(*command, "--at-once", "7") == 0
    ready = "".join(capsys.readouterr())
    for part in ("pipe", "otter", "kestrel"):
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
    given = items("otter")
    pipe = pipeline("""
@step
async def draft(ws):
    await Agent("writer").work(ws, "Write page.md.", writes="page.md")

@step
async def pipe(ws):
    await draft(ws)
""")
    errors = [TransientError("endpoint overloaded")]

    def writer(reply):
        if errors:
            raise errors.pop()
        if reply.number == 3:  # The first broke off, and the second is the first attempt.
            reply.write("page.md", "Rain.")

    world.agent("writer", writer)

    assert minicomb("run", pipe, *given, "--out", "june") == 0

    output = capsys.readouterr().out
    assert "\x1b" not in output, "no colours and no moving of the cursor"
    lines = [line for line in output.splitlines() if "otter" in line]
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
    while not Path("go-on").exists():
        await asyncio.sleep(0.02)
"""


def test_watch_follows_a_run_from_another_terminal_until_it_ends():
    given = items("otter")
    run = start("run", pipeline(WAITING), *given, "--out", "june")
    try:
        wait_for_start(run)
        watch = start("watch", "june")
        try:
            assert watch.stdout
            shown = ""
            while "otter" not in shown:
                line = watch.stdout.readline()
                assert line, f"watch ended before the run did:\n{shown}"
                shown += line
            Path("go-on").touch()
            shown += watch.communicate(timeout=10)[0]
            assert watch.returncode == 0
            assert re.search(r"\bdone\b", shown)
        finally:
            watch.kill()
        assert run.wait(timeout=10) == 0
    finally:
        run.kill()


def test_watch_waits_for_an_item_that_is_in_line(monkeypatch):
    def rest(seconds):
        Path("go-on").touch()  # Not before `watch` has looked and found that there is more to come.
        time.sleep(seconds)

    given = items("a", "b", "c")
    monkeypatch.setattr("minicomb.cli.commands.time", SimpleNamespace(sleep=rest, monotonic=time.monotonic))
    run = start("run", pipeline(WAITING), *given, "--out", "june", "--at-once", "1")
    try:
        wait_for_start(run)
        assert minicomb("watch", "june", "c") == 0
        assert run.wait(timeout=10) == 0
    finally:
        run.kill()


def test_a_command_tells_how_its_own_items_ended_whatever_others_do_with_them_later(capsys, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    given = items("a", "b")
    pipe = pipeline("""
import sys
from tests.core.test_cli import WITH_A_WORLD

@step
async def pipe(ws):
    if await ws.read("input/name.txt") == "b":
        Path("fixed").touch()
        again = ["resume", "june", "a"]
        other = await asyncio.create_subprocess_exec(sys.executable, "-c", WITH_A_WORLD, *again)
        note(f"exit-{await other.wait()}")
    elif not Path("fixed").exists():
        raise KeyError("habitat")
""")
    assert minicomb("run", pipe, *given, "--out", "june", "--at-once", "1") == 1
    assert "\nFailed  1\n" in capsys.readouterr().out
    assert calls() == ["exit-0"]
    assert minicomb("show", "june") == 0, "the record has the last word on the item itself"


def test_the_page_of_an_item_after_a_command_has_nothing_of_a_later_one(capsys, monkeypatch):
    def and_another_command(run, show):
        state = follow(run, show)
        Path("fixed").touch()
        assert start("resume", "june", "a").wait(timeout=10) == 0
        return state

    given = items("a")
    fails = pipeline("""
@step
async def pipe(ws):
    if not Path("fixed").exists():
        raise KeyError("habitat")
""")
    assert minicomb("run", fails, *given, "--out", "june") == 1
    follow = commands._follow
    monkeypatch.setattr(commands, "_follow", and_another_command)
    capsys.readouterr()
    assert minicomb("resume", "june", "a") == 1
    shown = capsys.readouterr().out
    assert shown.count("started again") == 1
    assert "another command has taken the item since then" in shown and "/output/" not in shown
    assert minicomb("show", "june", "a") == 0
    shown = capsys.readouterr().out
    assert shown.count("started again") == 2 and "/output/" in shown


def test_ctrl_c_stops_a_run_that_can_then_be_resumed():
    given = items("a")
    pipe = pipeline(WAITING)
    run = start("run", pipe, *given, "--out", "june")
    try:
        wait_for_start(run)
        run.send_signal(signal.SIGINT)
        output = run.communicate(timeout=10)[0]
    finally:
        run.kill()

    assert run.returncode != 0
    assert "Traceback" not in output
    assert not open_record(Path("june")).live

    Path("go-on").touch()
    assert minicomb("resume", "june") == 0
    assert calls() == ["started", "started"]


def test_show_tells_how_the_run_and_each_item_went(capsys):
    given = items("heron", "otter")
    pipe = pipeline("""
@check
def about_a_bird(ws):
    if ws.read("input/name.txt") != "heron":
        yield "page.md is not about a bird"

@step
async def draft(ws):
    await ws.write("page.md", "Rain.")

@step
async def pipe(ws):
    await draft(ws)
    (await verify(ws, [about_a_bird])).require()
    return {"words": 271}
""")
    assert minicomb("run", pipe, *given, "--out", "june") == 1
    capsys.readouterr()

    def shown(*arguments: str) -> str:
        assert minicomb("show", "june", *arguments) == 0
        return capsys.readouterr().out

    run = shown()
    assert "1 of 2 done" in run
    assert re.search(r"Rejected +1\n +otter .*about_a_bird\n", run)

    done = shown("heron")
    for part in ("done", "draft", "271", "june/items/heron"):
        assert part in done

    rejected = shown("otter")
    for part in ("rejected", "draft", "page.md is not about a bird", "june/items/otter"):
        assert part in rejected

    assert minicomb("watch", "june") == 1, "the run has ended, and one item is not done"
    capsys.readouterr()
    assert minicomb("show", "june", "nobody") == 2
    captured = capsys.readouterr()
    assert "heron" in captured.out + captured.err, "it names the items there are"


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

    assert open_record(Path("june")).item("item").ended["value"] == ["Yes.", "No."]
    given = {endpoint.key: endpoint.options for endpoint in world.endpoints}
    assert given == {"from-the-file": {}, "from-the-environment": {"region": "eu"}}
