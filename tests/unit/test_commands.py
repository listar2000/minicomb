"""What the core suite does not reach: runs that are stopped, die or lose their reader, and mistakes in a command."""

import io
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from minicomb.cli import _print, _steps, main
from minicomb.events import Event
from minicomb.record import open_record


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    return tmp_path


def write(name: str, body: str) -> None:
    """Save a pipeline called `pipe` as `<name>.py`. All tests share one process, so each needs its own name."""
    imports = "import asyncio, time\nfrom pathlib import Path\nfrom minicomb import step\n"
    Path(f"{name}.py").write_text(f"{imports}\n@step\nasync def pipe(ws):\n    Path('started').touch()\n{body}")


def start(name: str) -> subprocess.Popen[str]:
    """Run a pipeline in a process of its own, until it has begun."""
    run = subprocess.Popen(
        [sys.executable, "-c", "from minicomb.cli import entry; entry()", "run", f"{name}.py:pipe", "--out", "june"],
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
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


def test_pressing_ctrl_c_again_does_not_cut_the_clean_up_short():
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
    state = open_record(Path("june")).state()
    assert state.ended_at is not None
    assert state.items["item"].status == "waiting", "the same command goes on with it"


def test_ctrl_c_twice_ends_a_run_whose_pipeline_blocks_the_event_loop():
    write("blocks", "    time.sleep(60)\n")
    run = start("blocks")
    run.send_signal(signal.SIGINT)
    time.sleep(0.2)
    run.send_signal(signal.SIGINT)
    output = run.communicate(timeout=10)[0]

    assert run.returncode == 1
    assert "Traceback" not in output
    assert open_record(Path("june")).state().ended_at is not None


def test_a_run_whose_output_nobody_reads_any_more_stops_and_fails_no_item():
    write(
        "talks",
        "    for _ in range(500):\n        await tick(ws)\n\n@step\nasync def tick(ws): await asyncio.sleep(0.01)\n",
    )
    run = start("talks")
    assert run.stdout
    run.stdout.close()

    assert run.wait(timeout=10) == 1
    record = open_record(Path("june"))
    assert not record.live
    assert record.state().items["item"].status == "waiting"


def test_watch_and_show_tell_that_a_run_died(capsys):
    write("dies", "    await asyncio.sleep(60)\n")
    run = start("dies")
    run.kill()
    run.communicate()

    assert main(["watch", "june"]) == 1
    assert "died" in capsys.readouterr().out
    assert main(["show", "june", "item"]) == 0
    assert "waiting" in capsys.readouterr().out, "nothing is running any more"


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
        (["rnu"], "did you mean run?"),
        (["run"], "minicomb run PIPELINE [ITEMS] --out RECORD"),
        (["run", "a.py:pipe", "--ot", "june"], "did you mean --out?"),
        (["run", "a.py:pipe", "items", ""], "'' is one argument too many"),
        (["run", "a.py:pipe"], "--out runs/june"),
        (["run", "a.py:pipe", "--out", "june", "--set", "run.attempts"], "--set run.attempts=5"),
        (["run", "a.py:pipe", "--out", "june", "--at-once", "0"], "--at-once 0: expected a whole number, at least 1"),
        (["run", "a.py:pipe", "--out", "june", "--again", "done"], "--redo STEP"),
    ],
)
def test_a_mistake_in_a_command_is_answered_with_what_would_work(capsys, command, advice):
    assert main(command) == 2
    assert advice in capsys.readouterr().err


def test_output_that_cannot_show_our_marks_gets_question_marks(monkeypatch):
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="ascii"))
    _print("✓ heron")
    sys.stdout.seek(0)
    assert sys.stdout.read() == "? heron\n"


def test_what_a_step_cost_includes_the_steps_inside_it_and_earlier_runs():
    def run(start: float, *middle: tuple[str, str, dict]) -> list[Event]:
        steps = [("step_started", "pipe", {}), ("step_started", "pipe/draft", {})]
        steps += [
            *middle,
            ("step_ended", "pipe/draft", {"outcome": "done"}),
            ("step_ended", "pipe", {"outcome": "failed"}),
        ]
        inside = [Event(kind, start + n, "otter", step, data) for n, (kind, step, data) in enumerate(steps)]
        return [Event("item_started", start, "otter"), *inside, Event("run_ended", start + 100)]

    usage = {"input_tokens": 100, "output_tokens": 20, "cost_usd": 0.01}
    attempt = {"attempt": 1, "attempts": 3, "agent": "writer"}
    first = run(0, ("attempt_started", "pipe/draft", attempt), ("usage", "pipe/draft", usage), ("usage", "pipe", usage))
    steps = _steps([*first, *run(1000, ("call_reused", "pipe/draft", {"name": "writer.work"}))], "otter")

    assert [(path, step.status, step.seconds, step.attempts, step.tokens) for path, step in steps.items()] == [
        ("pipe", "failed", 6 + 4, 1, 240),
        ("pipe/draft", "done", 4 + 2, 1, 120),
    ]
