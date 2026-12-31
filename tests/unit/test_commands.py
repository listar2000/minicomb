"""What the core suite does not reach: runs that are stopped, die or lose their reader, and mistakes in a command."""

import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import minicomb.components.harbor
import minicomb.harbor
import minicomb.protocols
from minicomb.cli import commands, main
from minicomb.cli.output import print_all
from minicomb.cli.text import in_shell_lines
from minicomb.engine.record.names import find
from minicomb.errors import SettingsError, told_by
from tests.support.world import add_event, last_run, name_of, write_files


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
        [*entry, "run", f"{name}.py:pipe", *options],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    wait_for(Path("started").exists)
    return run


def wait_for(condition) -> None:
    limit = time.monotonic() + 25  # Loading Harbor for the first time is slow in CI.
    while not condition():
        assert time.monotonic() < limit, "it took too long"
        time.sleep(0.01)


def test_ctrl_c_does_not_cut_the_clean_up_short_however_often_it_is_pressed(capsys):
    write(
        "signals",
        """
    import os, signal
    try:
        for _ in range(3):
            os.kill(os.getpid(), signal.SIGINT)
        await asyncio.sleep(60)
    finally:
        os.kill(os.getpid(), signal.SIGINT)
        await asyncio.sleep(0.1)
        Path("stopped").touch()
""",
    )
    assert main(["run", "signals.py:pipe"]) == 1
    assert Path("stopped").exists()
    output = capsys.readouterr().out
    [item] = last_run().state().items.values()
    assert re.search(rf"Paused  1\n  {item.id} +0:00 +stopped\n", output), output
    assert item.status == "paused"


def test_a_later_ctrl_c_ends_a_run_whose_pipeline_blocks_the_event_loop():
    write("blocks", "    time.sleep(60)\n")
    run = start("blocks")
    run.send_signal(signal.SIGINT)
    time.sleep(1.1)
    run.send_signal(signal.SIGINT)
    output = run.communicate(timeout=10)[0]

    assert run.returncode == 1
    assert "Traceback" not in output
    assert last_run().events()[-1].data == {"how": "paused"}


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
    Path("minicomb.toml").write_text(
        f'{provider}[agent.solver]\nmodel = "far:some/model"\nservice = "harbor"\nharness = "terminus-2"'
    )
    if hangs == "info":
        Path("minicomb.toml").write_text(f'{provider}[agent.writer]\nmodel = "far:some/model"\n')
    write("asks", "    pass\nimport minicomb.harbor\n")
    entry = [sys.executable, "-c", "from minicomb.cli import entry; entry()"]
    run = subprocess.Popen([*entry, "run", "asks.py:pipe", *options], stdout=subprocess.PIPE)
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
    assert "Failed  1\n" in output, "the run had ended, so it is reported as usual"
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
    record = last_run()
    assert not record.live
    assert next(iter(record.state().items.values())).status == "paused"


def test_the_page_tells_that_a_run_died(capsys):
    write("dies", "    await asyncio.sleep(60)\n")
    run = start("dies")
    run.kill()
    run.communicate()
    [name] = last_run().ids()
    add_event(last_run().path, "machine_runs", name, id="box-1", use="docker", options={})

    assert main(["show", "--follow"]) == 1
    shown = capsys.readouterr().out
    assert "died" in shown
    told = f"These sandboxes may still run: box-1 of {name}, at docker. `minicomb pause {name}` stops them."
    assert told in " ".join(shown.split()), "and not whichever run is the last"
    assert main(["show", name]) == 0
    assert "waiting" in capsys.readouterr().out, "nothing is running any more"


def test_following_an_item_tells_only_of_it_and_ends_with_it(capsys):
    write(
        "watched",
        """
    if await ws.exists('input/sleeps'):
        await asyncio.sleep(60)
    await tick(ws)
    if await ws.exists('input/shy'):
        raise Reject('too shy')

@step
async def tick(ws):
    await asyncio.sleep(0.8)
""",
    )
    for file in ("heron/brave", "newt/shy", "owl/sleeps"):
        Path("items", file).parent.mkdir(parents=True)
        Path("items", file).touch()
    run = start("watched", "items/heron", "items/newt", "items/owl")
    try:
        heron, newt, owl = map(name_of, ("heron", "newt", "owl"))
        assert main(["show", newt, "--follow"]) == 1, "it was rejected"
        told = capsys.readouterr().out
        assert re.search(rf"{newt} +running", told)
        assert "too shy" in told
        assert heron not in told and owl not in told
        assert main(["show", heron, "--follow"]) == 0, "whatever the others do"
        assert last_run().live, "the run goes on"
    finally:
        run.kill()
        run.communicate()


def test_a_step_may_change_the_current_folder(capsys):
    write("moves", "    import os\n    os.chdir('/')\n")
    assert main(["run", "moves.py:pipe"]) == 0
    shown = capsys.readouterr().out
    assert "1 of 1 done" in shown
    assert shown.endswith(f"minicomb show {last_run().ids()[0]}\n"), "it is pasted where the run was started"


def test_resume_says_first_what_it_goes_on_with(capsys):
    does = "    await sing(ws, await look(ws))\n    if not await ws.exists('input/good'):\n"
    does += "        raise Reject('too shy')\n"
    write("improves", f"{does}\n@step\nasync def look(ws): return 1\n\n@step\nasync def sing(ws, seen): pass\n")
    for id in ("heron", "newt"):
        Path("items", id).mkdir(parents=True)
    Path("items/heron/good").touch()
    main(["run", "improves.py:pipe", "items/heron", "items/newt"])
    assert "goes on" not in capsys.readouterr().out

    def said(*options: str) -> str:
        main(["resume", *options])
        return capsys.readouterr().out.removeprefix(f"run {last_run().path.name}\n")

    assert said().startswith("There is nothing left to run. 1 done and 1 rejected stay as they are.\n")
    assert said("--rejected").startswith("This run goes on with 1 item. 1 done stays as it is.\n")
    replaced = f"Done before, and without output until done again: {name_of('heron')}."
    replaced += "\nMade again, and then what depends on it or was changed since: look.\n"
    told = said(name_of("heron"), "--redo", "look")
    assert told.startswith(f"This run goes on with 1 item.\n{replaced}")
    assert name_of("newt") not in told


def test_a_name_finds_its_run_or_item_and_no_name_the_run_that_was_started_last(capsys):
    write_files(
        Path("birds/runs"), {f"{item}/events.jsonl": "" for item in ("calm-red-owl/happy-tan-hen", "calm-big-emu/shy")}
    )
    for at, run in ((2, "calm-big-emu"), (3, ".minicomb-start-calm-new-gnu"), (1, "calm-red-owl")):
        write_files(Path("birds/runs", run), {"input.json": json.dumps({"items": [{}], "started_at": at})})
    here = Path("birds/runs").absolute()

    def finds(name: str | None) -> str:
        try:
            run, item = find(Path("birds"), name)
        except SettingsError as error:
            return str(error)
        return f"{run.relative_to(here)}, {item}"

    assert finds(None) == "calm-big-emu, None"
    assert finds("calm-red-owl") == finds("calm-r") == "calm-red-owl, None"
    assert finds("happy") == "calm-red-owl, happy-tan-hen"
    assert finds("calm") == '"calm" fits calm-big-emu and calm-red-owl'
    assert finds("happy-tan-hem") == 'there is no run or item "happy-tan-hem"; did you mean "happy-tan-hen"?'
    assert finds("") == 'there is no run or item "" in birds', "as of a variable that is not set"
    shutil.copytree(here / "calm-red-owl", here / "copy")
    assert finds("happy-tan-hen") == '"happy-tan-hen" fits calm-red-owl/happy-tan-hen and copy/happy-tan-hen'
    assert finds(None) == "calm-big-emu, None", "a copy is not newer than what it was made of"
    shutil.copytree(here / "calm-big-emu", here / "second")
    assert "calm-big-emu and second were started at the same time" in finds(None)


def test_resume_reads_the_pipeline_and_the_settings_where_the_run_was_started(capsys, monkeypatch, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    write("shy", "    raise Reject(f'too shy: {tone} {size} {Path(__file__).parent.name}')\n")
    Path("shy.py").write_text(Path("shy.py").read_text().replace("pipe(ws)", "pipe(ws, tone, size=1)"))
    Path("minicomb.toml").write_text('[pipeline]\ntone = "dry"\n')
    assert main(["run", "shy.py:pipe", "--set", "pipeline.size=2"]) == 1

    def reason(*options: str) -> str:
        assert main(["resume", "--records", str(project / "records"), "--rejected", *options]) == 1
        return next(iter(last_run(project / "records").state().items.values())).reason

    monkeypatch.chdir(tmp_path)
    assert reason() == "too shy: dry 2 project"
    assert reason("--set", "pipeline.size=3") == "too shy: dry 3 project"
    (project / "minicomb.toml").write_text('[pipeline]\ntone = "wet"\n')
    assert reason("--at-once", "1") == "too shy: wet 3 project", "what was changed for an item stays"

    (project / "minicomb.toml").unlink()
    before = capsys.readouterr() and {path: path.read_bytes() for path in project.rglob("*.json*")}
    assert main(["resume", "--records", str(project / "records"), "--rejected"]) == 2
    assert f"{project}/minicomb.toml: No such file" in capsys.readouterr().err
    assert {path: path.read_bytes() for path in project.rglob("*.json*")} == before

    (project / "minicomb.toml").write_text('[pipeline]\ntone = "dry"\n')
    moved, project = project, project.rename(tmp_path / "moved")
    monkeypatch.chdir(project)
    sys.modules.pop("shy")
    assert reason() == "too shy: dry 3 moved"
    assert (
        f"note: {moved} is gone, so the pipeline and the settings are read from {project}\n" in capsys.readouterr().err
    )


def test_a_moved_run_uses_the_code_and_the_settings_of_one_folder(capsys, monkeypatch, tmp_path):
    for name in ("project", "other"):
        (tmp_path / name).mkdir()
        monkeypatch.chdir(tmp_path / name)
        write("moved_away", "    raise Reject('no')\n")
    monkeypatch.chdir(tmp_path / "project")
    for id in "ab":
        Path("items", id).mkdir(parents=True)
    assert main(["run", "moved_away.py:pipe", "items/a", "items/b"]) == 1
    project = (tmp_path / "project").rename(tmp_path / "moved")
    sys.modules.pop("moved_away")
    monkeypatch.chdir(project)
    assert main(["resume", name_of("a"), "--rejected"]) == 1

    monkeypatch.chdir(tmp_path / "other")
    capsys.readouterr()
    assert main(["resume", "--records", str(project / "records"), "--rejected"]) == 2
    assert f"only one: {project}, {tmp_path / 'other'}. Go on from" in " ".join(capsys.readouterr().err.split())
    monkeypatch.chdir(project)
    assert main(["resume", "--rejected"]) == 1


def test_a_set_that_replaces_another_or_held_a_key(world, capsys, monkeypatch):
    write("sets_twice", "    pass\n")
    monkeypatch.setenv("BIRD_KEY", "sk-bird-0123456789")
    fake = 'use = "tests.support.fakes:Fake'
    provider = f'[provider.bird]\n{fake}Endpoint"\nkey_env = "BIRD_KEY"\n[agent.writer]\nmodel = "bird:small"\n'
    Path("minicomb.toml").write_text(f'{provider}[sandbox.default]\n{fake}SandboxProvider"\n')
    given = [
        "--set",
        "sandbox.default.options.build=mine",
        "--set",
        "sandbox.default.image=old",
        "--set",
        "agent.writer.env.TOKEN=sk-bird-0123456789",
    ]
    assert main(["run", "sets_twice.py:pipe", *given]) == 0
    capsys.readouterr()
    again = ["resume", "--redo", "pipe"]
    again += ["--set", "sandbox.default.build=image", "--set", "sandbox.default.options.image=mine"]
    assert main(again) == 2
    assert "add --set agent.writer.env.TOKEN=VALUE" in capsys.readouterr().err
    assert main([*again, "--set", "agent.writer.env.TOKEN=other"]) == 0
    command = last_run().command(*last_run().ids())
    own = [f"sandbox.default.options.{name}=mine" for name in ("build", "image")]  # Those of a plug-in.
    assert command and command.changes == (
        own[0],
        "sandbox.default.build=image",
        own[1],
        "agent.writer.env.TOKEN=other",
    )


@pytest.mark.parametrize("width", [10, 50])
def test_a_command_that_is_wider_than_the_page_goes_on_in_lines_that_a_shell_joins_again(width):
    command = """cd '/my notes' && minicomb run a.py:pipe 'the "wild" ones' --set 'x="a  b"' --out it\\'s"""
    lines = in_shell_lines(command, width)

    joined = "\n".join(lines).replace("\\\n", "")
    assert "\n" not in joined, "a shell would take the rest for another command"
    assert shlex.split(joined) == shlex.split(command)
    assert not any(re.search(r"--(set|out) \\$", line) for line in lines), "a value stays with its option"
    longest = len("  'the \"wild\" ones' \\")
    assert max(map(len, lines)) <= max(width, longest)


def test_a_bug_in_the_pipelines_file_is_shown_where_it_is(capsys):
    write("has_a_bug", "    pass\n\nwriter = Agnt('writer')\n")

    assert main(["run", "has_a_bug.py:pipe"]) == 2

    shown = capsys.readouterr().err
    assert 'has_a_bug.py", line 10' in shown
    assert "NameError: name 'Agnt' is not defined" in shown
    assert "importlib" not in shown, "only the pipeline's own code"


def test_a_mistake_in_a_command_is_answered_with_what_would_work(capsys):
    write("birds", "    pass\n")
    for id in ("Heron", "owl"):
        Path("items", id).mkdir(parents=True)
    assert main(["show"]) == 2
    assert "there is no run in records" in capsys.readouterr().err
    assert main(["run", "birds.py:pipe", "items/Heron/", "items/owl/"]) == 0
    june, heron = last_run().path.name, name_of("Heron")
    run = ["run", "birds.py:pipe", "items/Heron/", "items/owl/", "--dry"]
    capsys.readouterr()

    for command, advice in (
        (["run"], "Missing argument 'PIPELINE'.\n\n  minicomb run --help"),
        (["run", "birds.py:pipe", "-i", "a.json", "-i", "b.json", "--dry"], "put all items into one"),
        (["run", "birds.py:pipe", "-i", "a.json/", "--dry"], "a name with a slash at its end"),
        (["run", "birds.py:pipe", "-p", "--dry"], "its prompt is missing"),
        (["run", "birds.py:pipe", "-p", "--set=run.attempts=1"], "its prompt is missing"),
        (["run", "birds.py:pipe", "-p", "--help"], "its prompt is missing"),
        ([*run, "--set", "run.attempts"], "--set run.attempts=5"),
        (["resume", f"{heron}s"], f'did you mean "{heron}"?'),
        (["run", "birds.py", "--dry"], "such as birds.py:pipe; there is pipe"),
        (["run", "bird.py:pipe", "--dry"], 'did you mean "birds.py"?'),
        (["show", june, "2"], f"{june} is a run, and only an item has attempts"),
        (["export", june, "--version", "3f2a91c", "--to", "files"], f"{june} is a run, and only an item has versions"),
        (["run", "birds.py:pipe", "--records", "--dry"], "--records has no folder after it"),
        (["export", "--to", "files", "--records", ""], "--records has no folder after it"),
        (["run", "birds.py:pipe", "--records", "--dry", "--records", "mine"], "--records is there more than once"),
        (["show", heron, "--follow", "--graph"], f"{heron} is an item"),
        (["show", heron, "2", "--follow"], "--follow draws the page of a run or an item, and goes without 2"),
        (["show", "--all", "--json"], "--all lists the runs"),
    ):
        assert main(command) == 2
        assert advice in capsys.readouterr().err


def test_runs_and_items_are_told_apart_by_what_they_started_from(capsys, monkeypatch):
    monkeypatch.setenv("FORCE_COLOR", "1")  # As many CI systems set it. What goes to a file is plain all the same.
    write("poems", "    if 'fox' in prompt:\n        raise Reject('too sly')\n")
    Path("poems.py").write_text(Path("poems.py").read_text().replace("pipe(ws)", "pipe(ws, prompt)"))
    write_files(Path(), {"sea/tide.txt": "", "one.json": json.dumps({"items": [{"prompt": "A cat", "folder": "sea"}]})})
    assert main(["run", "poems.py:pipe", "-i", "one.json"]) == 0
    first = last_run().path
    assert main(["run", "poems.py:pipe", "-p", "A cat\non a laptop", "-p", f"A fox {'very ' * 50}far away"]) == 1
    second = last_run()
    capsys.readouterr()

    assert main(["show"]) == 0
    shown = capsys.readouterr().out
    assert re.search(r"\w+-\w+-\w+ +A cat on a laptop +0:00", shown)
    assert re.search(r"\w+-\w+-\w+ +A fox very [^\n]*… +0:00 +too sly", shown)
    assert main(["resume", "--rejected"]) == 1
    assert "A fox very" in capsys.readouterr().out, "a later command says it too"
    assert main(["show", first.name]) == 0
    assert "sea/, A cat" in capsys.readouterr().out

    [old] = first.glob("*/item.json")
    assert main(["show", "--all"]) == 0
    rows = capsys.readouterr().out.strip().splitlines()[1:]
    assert [row.split()[0] for row in rows] == [second.path.name, first.name], "the last one first"
    assert "✓ 1 done   ✗ 1 rejected" in rows[0]
    old.write_text(json.dumps(json.loads(old.read_text()) | {"format": 1}))
    assert main(["show", "--all"]) == 0, "one run of another version hides no other"
    assert "from another version" in capsys.readouterr().out.strip().splitlines()[-1]
    (second.path / "input.json").write_text("{}")
    assert main(["show", "--all"]) == 0, "nor does one that does not say when it was started"
    assert re.match(rf"{second.path.name} +unknown ", capsys.readouterr().out.strip().splitlines()[-1])


def test_a_redo_does_not_undo_what_another_one_did_while_it_checked_the_settings(monkeypatch):
    doubts, redo = commands._doubts, ["resume", "--redo", "pipe"]

    def meanwhile(*arguments):
        monkeypatch.setattr(commands, "_doubts", doubts)
        assert main([*redo, "--set", "pipeline.tone=new"]) == 0
        return []

    write("overlap", "    with open('log', 'a') as log:\n        print(tone, file=log)\n")
    Path("overlap.py").write_text(Path("overlap.py").read_text().replace("(ws)", "(ws, tone='old')"))
    assert main(["run", "overlap.py:pipe"]) == 0
    monkeypatch.setattr(commands, "_doubts", meanwhile)
    assert main(redo) == 2
    assert Path("log").read_text().split() == ["old", "new"]
    assert main(redo) == 0
    assert Path("log").read_text().split() == ["old", "new", "new"], "the setting is still there"


@pytest.mark.long
def test_every_public_name_can_be_looked_up_and_a_short_one_that_fits_several_lists_them(capsys):
    main(["api"])
    index = capsys.readouterr().out
    for module in (minicomb, minicomb.harbor, minicomb.components, minicomb.components.harbor, minicomb.protocols):
        for name in module.__all__:
            assert re.search(rf"^@?{name}\b", index, re.MULTILINE), name
            assert main(["api", name]) == 0
            assert f"from {module.__name__} import {name}\n" in capsys.readouterr().out

    assert re.search(r"^solve\(files, solver, times=\.\.\.\) ", index, re.MULTILINE)
    for name, call in (
        ("solve", "await solve(\n    files: Workspace | Version | Path,\n    solver:"),
        ("open_sandbox", "async with open_sandbox("),
        ("shell.ShellSandbox.run", "async def run(\n    self,"),
    ):
        main(["api", name])
        assert f"\n{call}" in capsys.readouterr().out
    # `verify` gives a judge only the files that it may see.
    assert main(["api", "Rubric.judge"]) == 2
    assert main(["api", "minicomb.solve"]) == 2
    assert 'did you mean "minicomb.harbor.solve"?' in capsys.readouterr().err

    main(["api", "components.harbor.explain_failures"])
    assert "question: str = QUESTION," in capsys.readouterr().out
    for module, names in (("components", {"pack", "proven"}), ("minicomb", {"step", "pack"})):
        main(["api", module])
        assert names <= {*re.findall(r"^@?(\w+)", capsys.readouterr().out, re.MULTILINE)}

    main(["api", "copy"])
    assert "await ws.copy(" in capsys.readouterr().out
    main(["api", "read"])
    assert re.findall(r"^[\w.]+", capsys.readouterr().out, re.MULTILINE) == ["ws.read", "version.read", "Harness.read"]
    assert main(["api", "ws.cpy"]) == 2
    assert 'did you mean "ws.copy"?' in capsys.readouterr().err


def test_a_record_in_another_format_is_refused_before_anything_happens(capsys):
    write("formats", "    pass\n")
    run = ["run", "formats.py:pipe"]
    assert main(run) == 0
    capsys.readouterr()
    Path("started").unlink()
    june = last_run().path
    [item] = june.glob("*/item.json")
    now = json.loads(item.read_text())
    item.write_text(json.dumps(now | {"format": now["format"] + 1, "version": "7.8.9"}))
    before = {file: file.read_bytes() for file in june.rglob("*") if file.is_file()}
    for command in (
        ["show"],
        ["show", "--follow"],
        ["export", "--to", "guides"],
        ["resume"],
        ["resume", "--redo", "pipe"],
    ):
        assert main(command) == 2
        shown = capsys.readouterr()
        assert shown.out == ""
        assert shown.err.startswith(f"error: {june.name} was written by minicomb 7.8.9, and version ")
        assert shown.err.endswith(f"minicomb@v7.8.9 minicomb show {june.name}\n")
    assert {file: file.read_bytes() for file in june.rglob("*") if file.is_file()} == before
    assert not Path("started").exists()


def test_dry_names_each_setting_as_set_takes_it(capsys):
    write("names", "    pass\n")
    place = '{ type = "singularity", kwargs = { singularity_force_pull = true } }'
    options = f"[service.harbor.options]\nenvironment = {place}\n"
    Path("minicomb.toml").write_text(f"{options}[sandbox.default]\ncpus = 4\n")
    assert main(["run", "names.py:pipe", "--dry"]) == 0
    said = capsys.readouterr().err
    assert re.search(
        r'environment.type = "singularity"\s+options.environment.kwargs.singularity_force_pull = true', said
    )
    assert re.search(r'image = "python:3.12" +cpus = 4 +memory_mb = 4096', said), "what the run uses, set or not"


def test_what_the_pipeline_will_miss_in_the_settings_is_told_before_it_starts(capsys):
    Path("judges.py").write_text('import reviews\nfrom minicomb import LLM\njudge = LLM("judge")\n')
    Path("reviews.py").write_text("from .judges import judge\n")
    write("misses", '    import reviews\n    from minicomb import Agent\n    writer = Agent("writer")\n')

    def told(settings: str | None) -> list[str]:
        if settings is not None:
            Path("minicomb.toml").write_text(settings)
        assert main(["run", "misses.py:pipe", "--dry"]) == 0
        return [line for line in capsys.readouterr().err.splitlines() if line.startswith("note: ")]

    lacks = "judges.py uses [llm.judge], which the settings do not have"
    assert told(None) == [f"note: misses.py uses [agent.writer] and {lacks}; there is no minicomb.toml here"]
    writer, judge = '[agent.writer]\nmodel = "bird:a/b"\n', '[llm.judge]\nmodel = "bird:a/b"\n'
    provider = '[provider.bird]\nuse = "tests.support.fakes:FakeEndpoint"\n'
    assert told(writer + judge + provider) == []
    default = writer.replace("writer", "default")
    misspelt = 'note: the settings have agent "writter", but misses.py has "writer"'
    assert told(writer.replace("writer", "writter") + default + judge + provider) == [misspelt]
    assert told(writer + judge.replace("judge", "jugde") + provider) == [
        'note: the settings have llm "jugde", but judges.py has "judge"',
        f"note: {lacks}",
    ]


def test_a_service_that_does_not_answer_holds_up_only_a_run_that_has_something_to_do(world, capsys):
    """An agent may reach it from its sandbox, so for that a note is enough."""
    write("asks", "    pass\n")
    provider = '[provider.bird]\nurl = "http://127.0.0.1:9/v1"\n'
    sandbox = '[sandbox.default]\nuse = "tests.support.fakes:FakeSandboxProvider"\n'

    def run(user: str, *options: str) -> tuple[int, bool]:
        Path("minicomb.toml").write_text(f'{provider}{sandbox}[{user}]\nmodel = "bird:small"\n')
        code = main([*options, *([] if "resume" in options else ["asks.py:pipe"])])
        return code, "provider.bird: nothing answers at http://127.0.0.1:9/v1" in capsys.readouterr().err

    assert run("llm.judge", "run") == (2, True)
    assert not Path("records").exists()
    assert run("agent.writer", "run") == (0, True)
    for user in "llm.judge", "agent.writer":
        assert run(user, "resume") == (0, False), "the run is done"
    assert run("agent.writer", "resume", "--redo", "pipe") == (0, True)


def test_a_new_name_in_set_that_looks_misspelt_is_pointed_out_but_not_refused(capsys):
    write("sets", "    pass\n")
    provider = '[provider.bird]\nuse = "tests.support.fakes:FakeEndpoint"\n'
    agents = "".join(f'[agent.{name}]\nmodel = "bird:a/b"\n' for name in ("default", "writer", "judge_strict"))
    Path("minicomb.toml").write_text(provider + agents)

    def notes(*names: str) -> list[str]:
        options = [part for name in names for part in ("--set", f"agent.{name}.model=bird:other/model")]
        assert main(["run", "sets.py:pipe", "--dry", *options]) == 0
        return [line for line in capsys.readouterr().err.splitlines() if line.startswith("note: ")]

    assert notes("writter") == ["note: --set makes a new table agent.writter; did you mean agent.writer?"]
    assert notes("judge_a", "judge", "painter", "writer", "default") == []


def test_output_that_cannot_show_our_marks_gets_question_marks(monkeypatch):
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="ascii"))
    print_all("✓ heron")
    sys.stdout.seek(0)
    assert sys.stdout.read() == "? heron\n"


def test_an_error_without_a_text_is_named():
    assert told_by(TimeoutError()) == "TimeoutError"


def test_items_that_were_running_when_a_run_died_are_not_shown_as_running_by_the_next(capsys):
    write("dies_early", "    if await ws.exists('input/sleeps'):\n        await asyncio.sleep(60)\n")
    for id in ("heron", "newt"):
        Path("items", id).mkdir(parents=True)
    Path("items/newt/sleeps").touch()
    run = start("dies_early", "items/heron", "items/newt", "--at-once", "2")
    wait_for(lambda: all(item.kept.steps for item in last_run().state().items.values()))
    run.kill()
    run.communicate()

    main(["resume", name_of("heron"), "--redo", "pipe"])

    shown = capsys.readouterr().out
    assert re.search(rf"{name_of('heron')} +running", shown)
    assert name_of("newt") not in shown, "nobody asked for it"


def test_what_someone_may_copy_is_never_cut(capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "60")
    reason = "still too vague after three rounds, because the page never names the habitat of the animal"
    write("rejects", f"    raise Reject({reason!r})\n")
    records = "./-a-rather-long-name-for-the-folder-of-all-records-that-nobody-will-want-to-type"
    assert main(["run", "rejects.py:pipe", "--records", records]) == 1
    run = last_run(Path(records))
    [name] = run.ids()
    shown = capsys.readouterr().out
    assert f"\nOne item:  minicomb show {name} --records {records}\n" in shown

    assert main(["show", name, "--records", records]) == 0
    shown = capsys.readouterr().out
    assert f"{Path(records)}/runs/{run.path.name}/{name}/workspace/\n" in shown
    assert reason in " ".join(shown.split())
