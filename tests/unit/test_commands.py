"""What the core suite does not reach: runs that are stopped, die or lose their reader, and mistakes in a command."""

import asyncio
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from importlib.metadata import version
from pathlib import Path

import pytest
from rich.text import Text

from minicomb.cli import main
from minicomb.cli.commands import _follow, _Stopped
from minicomb.cli.output import print_all
from minicomb.cli.text import offered
from minicomb.engine.events import Event
from minicomb.engine.record import RecordWriter, open_record
from minicomb.engine.secrets import Secrets
from minicomb.errors import MinicombError
from tests.support.world import add_event


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    return tmp_path


def write(name: str, body: str) -> None:
    """Save a pipeline called `pipe` as `<name>.py`. All tests share one process, so each needs its own name."""
    imports = "import asyncio, time\nfrom pathlib import Path\nfrom minicomb import Reject, check, step, verify\n"
    Path(f"{name}.py").write_text(f"{imports}\n@step\nasync def pipe(ws):\n    Path('started').touch()\n{body}")


def start(name: str, *options: str) -> subprocess.Popen[str]:
    """Run a pipeline in a process of its own, until it has begun."""
    entry = [sys.executable, "-c", "from minicomb.cli import entry; entry()"]
    run = subprocess.Popen(
        [*entry, "run", f"{name}.py:pipe", *options, "--out", "june"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    wait_for(Path("started").exists)
    return run


def wait_for(condition) -> None:
    limit = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < limit, "it took too long"
        time.sleep(0.01)


def test_pressing_ctrl_c_again_does_not_cut_the_clean_up_short(capsys):
    write(
        "slow_to_stop",
        """
    try:
        await asyncio.sleep(60)
    finally:
        Path("stopping").touch()
        await asyncio.sleep(0.3)
        Path("stopped").touch()
""",
    )
    run = start("slow_to_stop")
    run.send_signal(signal.SIGINT)
    wait_for(Path("stopping").exists)
    for _ in range(2):
        run.send_signal(signal.SIGINT)
        time.sleep(0.05)
    output = run.communicate(timeout=10)[0]

    assert Path("stopped").exists(), output
    assert run.returncode == 1
    assert "Traceback" not in output
    assert "The run was stopped, and 1 item is left." in output
    assert "Go on with what is left:\n  minicomb run slow_to_stop.py:pipe --out june\n" in output
    state = open_record(Path("june")).state()
    assert state.ended_at is not None
    assert state.items["item"].status == "waiting", "the same command goes on with it"
    assert main(["show", "june", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["resume"] == "minicomb run slow_to_stop.py:pipe --out june"


def test_several_signals_at_once_do_not_cut_the_clean_up_short():
    write(
        "signals",
        """
    import os, signal
    try:
        for _ in range(4):
            os.kill(os.getpid(), signal.SIGINT)
        await asyncio.sleep(60)
    finally:
        await asyncio.sleep(0.1)
        Path("stopped").touch()
""",
    )
    assert main(["run", "signals.py:pipe", "--out", "june"]) == 1
    assert Path("stopped").exists()


def test_a_later_ctrl_c_ends_a_run_whose_pipeline_blocks_the_event_loop():
    write("blocks", "    time.sleep(60)\n")
    run = start("blocks")
    run.send_signal(signal.SIGINT)
    time.sleep(1.1)
    run.send_signal(signal.SIGINT)
    output = run.communicate(timeout=10)[0]

    assert run.returncode == 1
    assert "Traceback" not in output
    assert open_record(Path("june")).state().ended_at is not None


@pytest.mark.parametrize("options", [[], ["--dry"]])
@pytest.mark.parametrize("hangs", ["info", "compose"])
def test_a_docker_that_hangs_before_the_run_ends_with_minicomb(hangs, options, monkeypatch):
    if hangs == "compose":
        pytest.importorskip("harbor")
    docker = Path("bin/docker")
    docker.parent.mkdir()
    docker.write_text(
        f'#!/bin/sh\n[ "$1" = {hangs} ] || exec echo 4\necho $$ > pid.new && mv pid.new pid\nexec sleep 60\n'
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", str(docker.parent.absolute()), prepend=os.pathsep)
    provider = '[provider.far]\nuse = "tests.support.fakes:FakeEndpoint"\n'
    Path("minicomb.toml").write_text(f'{provider}[agent.solver]\nharness = "terminus-2"\nmodel = "far:some/model"\n')
    if hangs == "info":
        Path("minicomb.toml").write_text(f'{provider}[agent.writer]\nmodel = "far:some/model"\n')
    write("asks", "    pass\n")
    entry = [sys.executable, "-c", "from minicomb.cli import entry; entry()"]
    run = subprocess.Popen([*entry, "run", "asks.py:pipe", "--out", "june", *options], stdout=subprocess.PIPE)
    wait_for(Path("pid").exists)
    run.terminate()  # It reaches minicomb alone, and Ctrl-C in a terminal would reach `docker` too.
    run.communicate(timeout=5)
    with pytest.raises(ProcessLookupError):
        os.kill(int(Path("pid").read_text()), 0)
    assert not Path("started").exists()


def test_a_thread_that_hangs_is_named_and_ctrl_c_ends_it():
    write("hangs", "    await asyncio.wait_for(asyncio.to_thread(time.sleep, 60), 0.1)\n")
    run = start("hangs")
    assert run.stdout
    output = ""
    while "Ctrl-C ends it" not in output:
        line = run.stdout.readline()
        assert line, output
        output += line
    run.send_signal(signal.SIGINT)
    output += run.communicate(timeout=10)[0]

    assert run.returncode == 1
    assert "1 failed" in output, "the run had ended, so it is reported as usual"
    assert "Traceback" not in output


def test_a_run_whose_output_nobody_reads_any_more_stops_and_fails_no_item():
    write(
        "talks",
        """
    for _ in range(500):
        await tick(ws)

@step
async def tick(ws):
    await verify(ws, [slow])

@check
async def slow(ws):
    await asyncio.sleep(0.01)
""",
    )
    run = start("talks")
    assert run.stdout
    run.stdout.close()

    assert run.wait(timeout=10) == 1, "and not 120, as when Python cannot write what is left"
    record = open_record(Path("june"))
    assert not record.live
    assert record.state().items["item"].status == "waiting"


def test_watch_and_show_tell_that_a_run_died(capsys):
    write("dies", "    await asyncio.sleep(60)\n")
    run = start("dies")
    run.kill()
    run.communicate()
    add_event(Path("june"), "machine_runs", id="box-1", use="docker", options={})

    assert main(["watch", "june"]) == 1
    shown = capsys.readouterr().out
    assert "died" in shown
    assert "These sandboxes may still run: box-1 of item, at docker." in shown
    assert main(["show", "june", "item"]) == 0
    assert "waiting" in capsys.readouterr().out, "nothing is running any more"


def test_watching_an_item_tells_only_of_it_and_ends_with_it(capsys):
    write(
        "watched",
        """
    if await ws.exists('sleeps'):
        await asyncio.sleep(60)
    await tick(ws)
    if await ws.exists('shy'):
        raise Reject('too shy')

@step
async def tick(ws):
    await asyncio.sleep(0.8)
""",
    )
    for file in ("heron/brave", "newt/shy", "owl/sleeps"):
        Path("items", file).parent.mkdir(parents=True)
        Path("items", file).touch()
    run = start("watched", "items")
    try:
        assert main(["watch", "june", "newt"]) == 1, "it was rejected"
        told = capsys.readouterr().out
        assert re.search(r"newt +running", told)
        assert "too shy" in told
        assert "heron" not in told and "owl" not in told
        assert main(["watch", "june", "heron"]) == 0, "whatever the others do"
        assert open_record(Path("june")).live, "the run goes on"
    finally:
        run.kill()
        run.communicate()


def test_watching_can_be_ended_and_says_how_to_go_on_with_it(capsys):
    write("goes_on", "    await asyncio.sleep(60)\n")
    run = start("goes_on")
    watch = subprocess.Popen(
        [sys.executable, "-c", "from minicomb.cli import entry; entry()", "watch", "june", "item"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        assert watch.stdout
        assert "running" in watch.stdout.readline()
        watch.send_signal(signal.SIGINT)
        assert "To follow it again: minicomb watch june item\n" in watch.communicate(timeout=10)[0]
        assert run.poll() is None, "the run goes on"
    finally:
        for each in (watch, run):
            each.kill()
            each.communicate()


def test_items_that_were_running_when_a_run_died_are_not_shown_as_running_by_the_next(capsys):
    write("dies_early", "    if await ws.exists('sleeps'):\n        await asyncio.sleep(60)\n")
    for id in ("heron", "newt"):
        Path("items", id).mkdir(parents=True)
    Path("items/newt/sleeps").touch()
    run = start("dies_early", "items", "--only", "newt")
    run.kill()
    run.communicate()

    main(["run", "dies_early.py:pipe", "items", "--out", "june", "--only", "heron"])

    shown = capsys.readouterr().out
    assert re.search("heron +running", shown)
    assert not re.search("newt +running", shown)
    assert "The run was stopped" not in shown, "nobody asked for newt"


def test_a_step_may_change_the_current_folder(capsys):
    write("moves", "    import os\n    os.chdir('/')\n")
    assert main(["run", "moves.py:pipe", "--out", "june"]) == 0
    assert "✓ 1 done" in capsys.readouterr().out


def test_a_resumed_run_shows_the_whole_record_but_no_line_twice(capsys):
    write("resumes", "    if await ws.read('topic.md') == 'newt':\n        raise Reject('too shy')\n")
    for id in ("heron", "newt"):
        Path("items", id).mkdir(parents=True)
        Path("items", id, "topic.md").write_text(id)
    command = ["run", "resumes.py:pipe", "items", "--out", "june"]
    assert main(command) == 1
    capsys.readouterr()

    assert main(command) == 1, "newt is still rejected"
    first, _, resumed = capsys.readouterr().out.partition("\n")
    left = "1 done and 1 rejected stay as they are, also after a change of the pipeline, until you name a step"
    assert first == f"There is nothing left to run. {left} to make again, with --redo STEP."
    assert "✓ 1 done   ✗ 1 rejected" in resumed
    assert "too shy" in resumed, "it is why the exit code is 1"
    assert "0:00  heron" not in resumed, "that was in the first run"
    assert main(["watch", "june"]) == 1
    assert capsys.readouterr().out == resumed


def test_a_resumed_run_says_what_it_runs_and_so_does_dry(capsys):
    does = "    await sing(ws, await look(ws))\n    if not await ws.exists('good'):\n        raise Reject('too shy')\n"
    write("improves", f"{does}\n@step\nasync def look(ws): return 1\n\n@step\nasync def sing(ws, seen): pass\n")
    for id in ("heron", "newt", "owl"):
        Path("items", id).mkdir(parents=True)
    Path("items/heron/good").touch()
    command = ["run", "improves.py:pipe", "items", "--out", "june"]

    def said(*options: str) -> str:
        main([*command, *options])
        return capsys.readouterr().out

    assert "goes on" not in said("--only", "heron", "--only", "newt")
    assert "last run" not in said("--dry")
    plan = "This run goes on with 1 item. 1 done and 1 rejected stay as they are."
    assert f"\n{plan}\n\n" in said("--dry")
    assert "with 1 item. 1 rejected stays as it is." in said("--dry", "--only", "newt", "--only", "owl")
    assert "with 2 items. 1 done stays as it is." in said("--dry", "--again", "rejected")
    assert "There is nothing left to run. 1 done stays as it is, also" in said("--dry", "--only", "heron")
    replaced = "Done before, and without results until done again: heron."
    replaced += "\nMade again, and then what depends on it or was changed since"
    assert f"with 1 item.\n{replaced}: look, pipe, sing.\n" in said("--dry", "--only", "heron", "--redo", "pipe")
    assert f"{replaced}: look.\n" in said("--dry", "--only", "heron", "--redo", "look")
    assert list(open_record(Path("june")).state().items) == ["heron", "newt"], "--dry started nothing"

    resumed = said()
    assert resumed.startswith(f"{plan}\n")
    assert re.search(r"3 items +0:00 +\$0\.00 +0 tokens +last run 0:00 \$0\.00", resumed)


def test_a_resumed_run_tells_which_ended_items_have_another_folder_now(capsys):
    write("tells", "    if await ws.read('topic.md') == 'fog':\n        raise Reject('too grey')\n")
    for id, topic in (("heron", "rain"), ("newt", "fog"), ("owl", "wind")):
        Path("items", id).mkdir(parents=True)
        Path("items", id, "topic.md").write_text(topic)
    command = ["run", "tells.py:pipe", "items", "--out", "june"]

    def said(*options: str) -> str:
        main([*command, *options])
        return capsys.readouterr().out

    said()
    assert "changed" not in said()
    whole = "minicomb run tells.py:pipe items --out june"
    rejected = said("--only", "newt")
    assert f"\nTry what was rejected again:\n  {whole} --only newt --again rejected\n" in rejected
    assert "--redo" not in rejected, "that would throw away what the item can go on with"

    Path("items/heron/topic.md").write_text("snow")
    for options in ([], ["--dry"], ["--only", "heron", "--only", "owl", "--dry"]):
        told = said(*options)
        assert "The folder of heron has changed since then.\n" in told
        again = f"\nRun again what has changed since it was done:\n  {whole} --redo pipe --only heron\n"
        assert again in told, "owl has not"
    said()
    assert main(["show", "june", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["plan"]["changed"] == ["heron"]
    assert "changed" not in said("--only", "owl", "--dry"), "nobody asked for heron"

    Path("items/newt/topic.md").write_text("ice")
    assert "The folders of heron, newt have changed since then.\n" in said("--dry")
    assert "This run goes on with 1 item.\n" in said("--redo", "pipe", "--only", "heron")
    assert "This run goes on with 1 item." in said("--again", "rejected")
    assert "✓ 3 done" in said()
    assert "changed" not in said()


def test_dry_finds_a_record_that_a_run_could_not_use(capsys):
    for name in ("sings", "swims"):
        write(f"{name}_first", "    pass\n")
    source = Path("swims_first.py").read_text().replace("def pipe", "def swim")
    Path("swims_first.py").write_text(source)
    assert main(["run", "sings_first.py:pipe", "--out", "june"]) == 0
    Path("notes").mkdir()
    Path("notes/a.md").touch()
    capsys.readouterr()

    assert main(["run", "swims_first.py:swim", "--out", "june", "--dry"]) == 2
    assert "june is a record of pipe, not of swim" in capsys.readouterr().err
    assert main(["run", "sings_first.py:pipe", "--out", "notes", "--dry"]) == 2
    assert "notes is not empty and holds no record" in capsys.readouterr().err
    other = RecordWriter(Path("june"), Secrets(()))
    other.open("pipe")
    assert main(["run", "sings_first.py:pipe", "--out", "june", "--dry"]) == 2
    in_use = "june is in use by another run. To follow that one:\n\n  minicomb watch june\n"
    assert in_use in capsys.readouterr().err
    other.close()
    assert main(["run", "sings_first.py:pipe", "--out", "june", "--dry", "--redo", "swim"]) == 2
    assert "has called swim" in capsys.readouterr().err


def test_only_visible_folders_are_items():
    write("counts", "    pass\n")
    for name in ("heron/page.md", "owl/page.md", "README.md", ".git/HEAD"):
        path = Path("items", name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    assert main(["run", "counts.py:pipe", "items", "--out", "june"]) == 0
    assert list(open_record(Path("june")).state().items) == ["heron", "owl"]


def test_what_someone_may_copy_is_never_cut(capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "60")
    reason = "still too vague after three rounds, because the page never names the habitat of the animal"
    write("rejects", f"    raise Reject({reason!r})\n")
    id = "-a-rather-long-name-for-an-item-that-nobody-will-want-to-type"
    Path("items", id).mkdir(parents=True)
    assert main(["run", "rejects.py:pipe", "items", "--out", "june"]) == 1
    shown = capsys.readouterr().out
    assert f"  minicomb show june -- {id}\n" in shown
    assert "  minicomb run rejects.py:pipe items --out june --again rejected\n" in shown

    assert main(["show", "june", "--", id]) == 0
    shown = capsys.readouterr().out
    assert f"june/items/{id}/workspace/\n" in shown
    assert reason in " ".join(shown.split())


def test_the_command_that_goes_on_with_a_run_can_be_pasted_anywhere(capsys, monkeypatch, tmp_path):
    write("shy", "    raise Reject('too shy')\n")
    for id in ("heron", "owl"):
        Path("my items", id).mkdir(parents=True)
    given = ["--set", "run.attempts=5", "--at-once", "2"]
    assert main(["run", "shy.py:pipe", "my items", *given, "--only", "heron", "--out", "june"]) == 1

    def next_command() -> str:
        """The last line has it, and nothing else."""
        return capsys.readouterr().out.splitlines()[-1].strip()

    command = (
        "minicomb run shy.py:pipe 'my items' --at-once 2 --set run.attempts=5 --out june --only heron --again rejected"
    )
    assert next_command() == command
    assert main(shlex.split(command)[1:]) == 1
    assert next_command() == command
    assert list(open_record(Path("june")).state().items) == ["heron"], "it starts nothing that nobody asked for"

    folder = Path.cwd()
    monkeypatch.chdir(tmp_path.parent)
    assert main(["show", os.path.relpath(folder / "june")]) == 0
    assert next_command() == f"cd {folder} && {command.replace('--out june', f'--out {folder}/june')}"


def test_the_command_after_a_failure_starts_only_what_was_asked_for(capsys):
    write("breaks", "    raise KeyError('habitat')\n")
    for id in ("heron", "owl"):
        Path("items", id).mkdir(parents=True)
    assert main(["run", "breaks.py:pipe", "items", "--out", "june", "--only", "heron"]) == 1
    assert capsys.readouterr().out.endswith("  minicomb run breaks.py:pipe items --out june --only heron\n")


@pytest.mark.parametrize("width", [10, 30, 50, 80, 200])
def test_a_command_that_is_wider_than_the_page_goes_on_in_lines_that_a_shell_joins_again(width):
    command = """cd '/my notes' && minicomb run a.py:pipe 'the "wild" ones' --set 'x="a  b"' --out it\\'s --only=-a"""
    says, *lines = offered([("Try it again", command)], width)

    assert says.plain == "Try it again:"
    joined = "\n".join(line.plain for line in lines).replace("\\\n", "")
    assert "\n" not in joined, "a shell would take the rest for another command"
    assert shlex.split(joined) == shlex.split(command)
    assert not any(re.search(r"--(set|out) \\$", line.plain) for line in lines), "a value stays with its option"
    longest = len("    'the \"wild\" ones' \\")
    assert max(line.cell_len for line in lines) <= max(width, longest)


def test_the_page_of_a_run_has_what_the_pipeline_returned(capsys):
    write("sings", "    return await ws.read('song') if await ws.exists('song') else None\n")
    for id, song in {"heron": "kraak", "wren": "a long and loud trill " * 5}.items():
        Path("items", id).mkdir(parents=True)
        Path("items", id, "song").write_text(song)
    Path("items/newt").mkdir()
    assert main(["run", "sings.py:pipe", "items", "--out", "june"]) == 0
    capsys.readouterr()

    assert main(["show", "june"]) == 0
    heron, newt, wren = (line for line in capsys.readouterr().out.splitlines() if line.startswith("✓ ") and "$" in line)
    assert heron.endswith('"kraak"')
    assert newt.endswith("$0.00")
    assert wren.endswith('trill "'), "nothing is cut where there is no edge"

    assert main(["show", "june", "heron"]) == 0
    assert "june/results/heron/\n" in capsys.readouterr().out


def test_a_bug_in_the_pipelines_file_is_shown_where_it_is(capsys):
    write("has_a_bug", "    pass\n\nwriter = Agnt('writer')\n")

    assert main(["run", "has_a_bug.py:pipe", "--out", "june"]) == 2

    shown = capsys.readouterr().err
    assert 'has_a_bug.py", line 10' in shown
    assert "NameError: name 'Agnt' is not defined" in shown
    assert "importlib" not in shown, "only the pipeline's own code"


@pytest.mark.parametrize(
    ("command", "advice"),
    [
        (["rnu"], "Did you mean 'run'?"),
        (["run"], "Missing argument 'PIPELINE'.\n\n  minicomb run --help"),
        (["run", "a.py:pipe", "--ot", "june"], "Did you mean one of: '--out'"),
        (["run", "a.py:pipe", "items", "more"], "unexpected extra argument (more)"),
        (["run", "a.py:pipe", "--dry=1"], "'--dry' does not take a value"),
        (["run", "a.py:pipe"], "--out runs/june"),
        (["run", "a.py:pipe", "--out", "june", "--set", "run.attempts"], "--set run.attempts=5"),
        (["run", "a.py:pipe", "--out", "june", "--at-once", "0"], "0 is not in the range x>=1"),
        (["run", "a.py:pipe", "--out", "june", "--again", "done"], "use --redo STEP"),
        (["list"], "No such command 'list'"),
    ],
)
def test_a_mistake_in_a_command_is_answered_with_what_would_work(capsys, command, advice):
    assert main(command) == 2
    assert advice in capsys.readouterr().err


def test_a_wrong_name_is_answered_with_the_right_one(capsys, service):
    write("birds", "    pass\n")
    for id in ("Heron", "owl"):
        Path("items", id).mkdir(parents=True)
    Path("minicomb.toml").write_text(f'[provider.proxy]\nurl = "{service}"\n[llm.writer]\nmodel = "proxy:small"\n')
    run = ["run", "birds.py:pipe", "items/", "--out", "runs/june"]
    assert main([*run, "--only", "items/Heron/"]) == 0, "as the shell completes it"
    assert main(["show", "runs/june", "Heron/"]) == 0
    assert "Heron   done" in capsys.readouterr().out

    def error(*command: str) -> str:
        assert main(command) == 2
        return capsys.readouterr().err

    assert 'did you mean "Heron"?' in error("show", "runs/june", "heron")
    assert 'did you mean "Heron"?' in error("show", "runs/june", "he"), "it begins like that"
    assert "there is Heron" in error("show", "runs/june", "x")
    assert 'did you mean "owl"?' in error(*run, "--only", "olw")
    assert 'did you mean "runs/june"?' in error("show", "runs/jun")
    for name in ("v0.1", "v0.2", "v0.9"):
        shutil.copytree("runs/june", f"records/{name}")
    assert 'did you mean "records/v0.2"?' in error("show", "records/v0.2x"), "only .py is an ending"
    assert "holds no record; there is runs/june" in error("show", "runs/x"), "that it is in runs says nothing"
    assert "there is runs/june" in error("watch", "runs")
    assert "such as birds.py:pipe; there is pipe" in error("run", "birds.py", "items/", "--out", "runs/july")
    assert 'did you mean "pipe"?' in error("run", "birds.py:pip", "items/", "--out", "runs/july")
    assert 'did you mean "birds.py"?' in error("run", "bird.py:pipe", "items/", "--out", "runs/july")
    assert "there is no such file\n" in error("run", "trips.py:pipe", "items/", "--out", "runs/july"), "but for .py"
    assert 'did you mean "items"?' in error("run", "birds.py:pipe", "item", "--out", "runs/july")
    assert "there is no such folder\n" in error("run", "birds.py:pipe", "elsewhere/animals", "--out", "runs/july")
    assert 'a run without ITEMS has no item "x"' in error("run", "birds.py:pipe", "--only", "x", "--dry")
    for several in ("Heron,owl", "items/Heron,items/owl"):
        assert "repeat --only for each one" in error(*run, "--only", several)
    assert 'did you mean "owl"?' in error(*run, "--only", "elsewhere/owl")
    assert "give the folder around it, and --only owl" in error("run", "birds.py:pipe", "items/owl", "--dry")
    os.chdir("items/owl")
    assert error("run", "../../birds.py:pipe", ".", "--dry").endswith("--only owl\n")


def test_an_item_in_the_place_of_the_record_is_answered_with_the_right_command(capsys):
    write("swaps", "    pass\n")
    Path("items/heron").mkdir(parents=True)
    assert main(["run", "swaps.py:pipe", "items/", "--out", "runs/june"]) == 0
    capsys.readouterr()

    def meant(*command: str) -> str:
        assert main(command) == 2
        return capsys.readouterr().err.splitlines()[-1].strip()

    assert meant("show", "heron", "runs/june") == "minicomb show runs/june heron"
    assert meant("watch", "runs/june/items/heron") == "minicomb watch runs/june heron"
    assert meant("watch", "runs/june/items/heron", "1") == "minicomb watch runs/june heron"
    assert meant("show", "runs/june/results/heron/") == "minicomb show runs/june heron"
    assert meant("show", "runs/june/items", "heron") == "minicomb show runs/june heron"
    assert meant("show", "runs/june/items") == "minicomb show runs/june"
    assert meant("show", "runs/june/items/heron", "2") == "minicomb show runs/june heron 2"
    assert meant("show", "heron", "runs/june", "2") == "minicomb show runs/june heron 2"
    os.chdir("runs/june")
    assert meant("show", "items/heron") == "minicomb show . heron"
    assert main(["show", "../jun"]) == 2
    assert 'did you mean "../june"?' in capsys.readouterr().err


def test_a_run_that_forgets_its_items_does_not_add_one_more(capsys):
    write("forgets", "    pass\n")
    Path("items/heron").mkdir(parents=True)
    run = ["run", "forgets.py:pipe", "--out", "june"]
    assert main([*run[:2], "items", *run[2:]]) == 0
    for command in (run, [*run, "--dry"]):
        assert main(command) == 2
        assert "ITEMS is missing" in (shown := capsys.readouterr().err)
        assert shown.endswith("\n  minicomb run forgets.py:pipe items --out june\n")
    assert list(open_record(Path("june")).state().items) == ["heron"]

    path = Path("june/run.json")
    before = json.loads(path.read_text())
    before["command"]["arguments"].remove("items")
    path.write_text(json.dumps(before))
    assert main(run) == 2
    assert capsys.readouterr().err == "error: ITEMS is missing, and june has the items of a folder.\n"


def test_a_record_in_another_format_is_refused_before_anything_happens(capsys, monkeypatch):
    write("formats", "    pass\n")
    Path("items/heron").mkdir(parents=True)
    run = ["run", "formats.py:pipe", "items", "--out", "june"]
    assert main(run) == 0
    path = Path("june/run.json")
    now = json.loads(path.read_text())
    assert now["version"] == version("minicomb")
    capsys.readouterr()

    of_v0_1_1 = {name: value for name, value in now.items() if name not in ("format", "version")}
    of_v0_1_0 = {name: value for name, value in of_v0_1_1.items() if name != "command"}
    Path("started").unlink()
    of_later = now | {"format": now["format"] + 1, "version": "7.8.9"}
    for told, by in ((of_v0_1_0, "0.1.0"), (of_v0_1_1, "0.1.1"), (of_later, "7.8.9")):
        path.write_text(json.dumps(told))
        before = {file: file.read_bytes() for file in Path("june").rglob("*") if file.is_file()}
        looks = [["show", "june"], ["show", "june", "heron", "--json"], ["watch", "june"]]
        for command in (*looks, run, [*run, "--dry"], [*run, "--redo", "pipe"], [*run[:2], *run[3:]]):
            assert main(command) == 2
            shown = capsys.readouterr()
            assert shown.out == ""
            assert shown.err.startswith(f"error: june was written by minicomb {by}, and version ")
            assert shown.err.endswith(f"minicomb@v{by} minicomb show june\n")
        assert {file: file.read_bytes() for file in Path("june").rglob("*") if file.is_file()} == before
    assert not Path("started").exists()

    path.write_text(json.dumps(now | {"format": now["format"] + 1, "version": "7.8.9.dev0"}))
    assert main(["show", "june"]) == 2
    assert capsys.readouterr().err.endswith("No release has 7.8.9.dev0, so only the commit that wrote it can.\n")

    path.write_text(json.dumps(of_v0_1_1))
    monkeypatch.setenv("FORCE_COLOR", "1")
    source = "git+https://github.com/listar2000/minicomb@v0.1.1"
    for width in ("70", "40"):  # The address alone is wider than the second.
        monkeypatch.setenv("COLUMNS", width)
        assert main(["show", "june"]) == 2
        command = Text.from_ansi(capsys.readouterr().err).plain.partition("\n\n")[2]
        assert command.count("\n") > 1, "it is wider than the terminal"
        assert shlex.split(command.replace("\\\n", "")) == ["uvx", "--from", source, "minicomb", "show", "june"]
        assert command.count("\n") == command.count("\\\n") + 1, "a shell reads it as one command"


def test_dry_names_each_setting_as_set_takes_it(capsys):
    write("names", "    pass\n")
    Path("minicomb.toml").write_text('[trials.options]\nenvironment = { type = "modal", kwargs = { idle_s = 60 } }\n')
    command = ["run", "names.py:pipe", "--dry"]
    assert main(command) == 0
    before = capsys.readouterr().out
    pairs = re.findall(r"options\S+ = \S+", before)
    assert "image" not in before, "there is no table for a sandbox"
    assert pairs == ['options.environment.type = "modal"', "options.environment.kwargs.idle_s = 60"]
    Path("minicomb.toml").unlink()
    again = [part for pair in pairs for part in ("--set", f"trials.{pair.replace(' ', '')}")]
    assert main([*command, *again]) == 0
    assert capsys.readouterr().out == before

    kwargs = '[trials.options.environment]\nkwargs = { "10.0.0.1" = 80 }\n'
    Path("minicomb.toml").write_text(f"{kwargs}[sandbox.default]\ncpus = 4\n")
    assert main(command) == 0
    said = capsys.readouterr().out
    assert 'options.environment.kwargs = {"10.0.0.1": 80}' in said, "--set takes a dot for a table in a table"
    assert re.search(r'image = "python:3.12" +cpus = 4 +memory_mb = 4096', said), "what the run uses, set or not"


def test_what_the_settings_give_the_pipeline_has_to_fit_it(capsys):
    write("fits", "    pass\n")
    source = Path("fits.py").read_text().replace("pipe(ws)", "pipe(ws, city, days=1)")
    Path("fits.py").write_text(source)

    def error(*settings: str) -> str:
        options = [part for each in settings for part in ("--set", f"pipeline.{each}")]
        assert main(["run", "fits.py:pipe", "--dry", *options]) == 2
        return capsys.readouterr().err

    told = error("citty=Oslo")
    assert '[pipeline]: pipe takes no "citty"; did you mean "city"?' in told and "--settings FILE" in told
    assert "[pipeline] does not fit pipe: missing a required argument: 'city'" in error("days=2")
    Path("fits_nothing.py").write_text("from minicomb import step\n\n@step\nasync def pipe():\n    pass\n")
    assert main(["run", "fits_nothing.py:pipe", "--dry"]) == 2
    assert "does not fit pipe: too many positional arguments" in capsys.readouterr().err


def test_what_the_pipeline_will_miss_in_the_settings_is_told_before_it_starts(capsys):
    imports = "from minicomb import Agent, LLM, step\n"
    agents = 'writer, judge = Agent("writer"), LLM("judge")\n'
    Path("misses.py").write_text(f"{imports}{agents}\n@step\nasync def pipe(ws):\n    pass\n")

    def told(settings: str | None) -> tuple[list[str], bool]:
        if settings is not None:
            Path("minicomb.toml").write_text(settings)
        assert main(["run", "misses.py:pipe", "--dry"]) == 0
        out, err = capsys.readouterr()
        return err.splitlines(), "Ready to run." in out

    lacks = "note: misses.py uses {}, which the settings do not have"
    assert told(None) == ([lacks.format("[agent.writer], [llm.judge]") + "; there is no minicomb.toml here"], False)
    writer, judge = '[agent.writer]\nmodel = "bird:a/b"\n', '[llm.judge]\nmodel = "bird:a/b"\n'
    provider = '[provider.bird]\nuse = "tests.support.fakes:FakeEndpoint"\n'
    assert told(writer + judge + provider) == ([], True)
    assert told(writer + 'sandbox = "big"\n' + judge + provider) == ([lacks.format("[sandbox.big]")], False)
    default = writer.replace("writer", "default")
    misspelt = 'note: the settings have agent "writter", but misses.py has "writer"'
    assert told(writer.replace("writer", "writter") + default + judge + provider) == ([misspelt], False)


def test_a_run_points_out_what_it_will_miss_and_starts_anyway(capsys):
    Path("lacks.py").write_text(
        "from minicomb import Agent, step\nwriter = Agent('writer')\n@step\nasync def pipe(ws):\n    pass\n"
    )
    assert main(["run", "lacks.py:pipe", "--out", "june"]) == 0
    assert "note: lacks.py uses [agent.writer]" in capsys.readouterr().err


def test_a_run_asks_its_providers_only_while_there_is_something_to_run(service, capsys):
    write("runs_again", "    pass\n")

    def run(url: str) -> int:
        Path("minicomb.toml").write_text(f'[provider.bird]\nurl = "{url}"\n[llm.judge]\nmodel = "bird:small"\n')
        return main(["run", "runs_again.py:pipe", "--out", "june"])

    nowhere = "http://127.0.0.1:9/v1"
    assert run(nowhere) == 2
    assert f"provider.bird: nothing answers at {nowhere}" in capsys.readouterr().err
    assert not Path("june").exists()
    assert run(service) == 0
    assert run(nowhere) == 0, "a finished run can be looked at while its provider is down"


def test_a_run_that_is_stopped_says_so_while_it_cleans_up():
    stopping, said = threading.Event(), []

    async def run(on_event) -> None:
        on_event(Event("run_started", 0))
        os.kill(os.getpid(), signal.SIGINT)
        try:
            await asyncio.sleep(10)
        finally:
            said.append(stopping.is_set())

    with pytest.raises(_Stopped):
        _follow(run, lambda event: said.append(stopping.is_set()), stopping)
    assert said == [False, True]


def test_a_provider_that_cannot_work_is_found_before_anything_starts(capsys):
    write("asks", "    pass\n")
    for settings, problem in (
        ('url = "host/v1"', "error: provider.bird: "),
        ('use = "prxoy"', "no such plug-in; use vercel, bedrock, proxy"),
        ('url = "https://host/v1"\nkey_env = "NO_SUCH_KEY"', "NO_SUCH_KEY is not set"),
    ):
        Path("minicomb.toml").write_text(f'[agent.writer]\nmodel = "bird:a/b"\n[provider.bird]\n{settings}\n')
        assert main(["run", "asks.py:pipe", "--dry"]) == 2
        assert problem in capsys.readouterr().err


def test_a_new_name_in_set_that_looks_misspelt_is_pointed_out_but_not_refused(capsys):
    write("sets", "    pass\n")
    names = "default", "writer", "judge_strict"
    provider = '[provider.bird]\nuse = "tests.support.fakes:FakeEndpoint"\n'
    agents = "".join(f'[agent.{name}]\nmodel = "bird:a/b"\n' for name in names)
    Path("minicomb.toml").write_text(provider + agents)

    def notes(*names: str) -> list[str]:
        options = [part for name in names for part in ("--set", f"agent.{name}.model=bird:other/model")]
        assert main(["run", "sets.py:pipe", "--dry", *options]) == 0
        return [line for line in capsys.readouterr().err.splitlines() if line.startswith("note: ")]

    assert notes("writter") == ["note: --set makes a new table agent.writter; did you mean agent.writer?"]
    assert notes("defualt") == ["note: --set makes a new table agent.defualt; did you mean agent.default?"]
    assert notes("WRITER") == ["note: --set makes a new table agent.WRITER; did you mean agent.writer?"]
    assert notes("judge_a", "judge_b", "judge", "painter", "writer", "default") == []


def test_an_agents_model_that_its_service_does_not_list_is_pointed_out_but_not_refused(service, capsys):
    """Claude Code, for example, takes the end off `some/model[1m]` before it asks."""
    write("lists", "    pass\n")

    def notes(url: str, model: str) -> list[str]:
        sandbox = '[sandbox.default]\nuse = "tests.support.fakes:FakeSandboxProvider"\n'
        agent = f'[agent.writer]\nharness = "claude-code"\nmodel = "bird:{model}"\n'
        Path("minicomb.toml").write_text(f'[provider.bird]\nurl = "{url}"\n{sandbox}{agent}')
        assert main(["run", "lists.py:pipe", "--dry"]) == 0
        return [line for line in capsys.readouterr().err.splitlines() if line.startswith("note: ")]

    unlisted = 'note: provider.bird: it does not list the model "smal"; did you mean "small"?'
    assert (notes(service, "small"), notes(service, "smal")) == ([], [unlisted])
    assert "nothing answers at http://127.0.0.1:9/v1" in notes("http://127.0.0.1:9/v1", "small")[0]


def test_a_finished_run_asks_no_service(capsys):
    """One that is down would hold it up."""
    write("done", "    pass\n")
    sandbox = '[sandbox.default]\nuse = "tests.support.fakes:FakeSandboxProvider"\n'
    Path("minicomb.toml").write_text(
        f'[provider.bird]\nurl = "http://127.0.0.1:9/v1"\n{sandbox}[agent.writer]\nmodel = "bird:small"\n'
    )
    run = ["run", "done.py:pipe", "--out", "june"]
    noted = []
    for command in run, run, [*run, "--dry"], [*run, "--redo", "pipe"]:
        assert main(command) == 0
        noted.append("nothing answers" in capsys.readouterr().err)
    assert noted == [True, False, False, True]


def test_help_says_where_the_docs_are_and_what_the_exit_code_means(capsys):
    for command in ("run", "watch"):
        assert main([command, "--help"]) == 0
        shown = capsys.readouterr().out
        assert "The exit code is " in shown and "/docs/cli.md" in shown
    assert main(["--version"]) == 0
    assert re.fullmatch(r"minicomb \d+\.\d+\.\d+\S*\n", capsys.readouterr().out)


def test_output_that_cannot_show_our_marks_gets_question_marks(monkeypatch):
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="ascii"))
    print_all("✓ heron")
    sys.stdout.seek(0)
    assert sys.stdout.read() == "? heron\n"


@pytest.mark.parametrize("error", [TimeoutError(), MinicombError()])
def test_an_error_without_a_text_is_named(error, monkeypatch, capsys):
    def fail(_):
        raise error

    monkeypatch.setattr("minicomb.cli.commands.open_record", fail)
    assert main(["show", "june"]) == 2
    assert capsys.readouterr().err == f"error: {type(error).__name__}\n"
