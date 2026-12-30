"""The rules of an item's history, for layers on a machine. It has to be one that nobody needs afterwards."""

import asyncio
import json
import os
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from minicomb.engine import layers
from minicomb.engine.history import ViewSpec, new_id
from minicomb.engine.layers import Layers
from minicomb.engine.secrets import Secrets
from minicomb.errors import TransientError
from minicomb.protocols import SandboxSpec
from tests.support import this_machine
from tests.support.history_rules import *  # noqa: F403
from tests.support.makers import Machines, repeat
from tests.support.random_history import work_at_random

pytestmark = [
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.skipif(not this_machine.is_ready(), reason="needs root on a machine that nobody needs afterwards"),
]

MEMORY_MB = 2048


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def maker(tmp_path_factory):
    machines = Machines(
        Layers,
        this_machine.ThisMachine(tmp_path_factory.mktemp("machines")),
        SandboxSpec(memory_mb=MEMORY_MB),
        own_system=True,
        crash="pkill -9 -f /mc/helper",
    )
    yield machines
    await machines.stop_all()


SECONDS = float(os.environ.get("MINICOMB_SECONDS", 4))


@pytest.mark.timeout(SECONDS + 200)
async def test_random_work_follows_the_rules(maker, tmp_path):
    print(await work_at_random(maker, tmp_path, int(os.environ.get("MINICOMB_SEED", 1)), SECONDS))


# What only a box can do, and the rules do not say


@pytest_asyncio.fixture(loop_scope="module")
async def view(maker, tmp_path):
    history = await maker.make(tmp_path / "record")
    yield await history.open(await history.begin(None, new_id()), ViewSpec(writes=None))
    await history.close()


async def test_a_view_does_not_see_the_history(view):
    """Neither the contents of the folder nor its name."""
    place = Path(view.history.machine.place)
    assert (await view.exec(f"ls -a {place.parent}")).stdout.split() == [".", ".."]


async def test_a_view_sees_nothing_of_other_views_on_the_machine(view):
    """Also not where the provider keeps what their commands said."""
    said = new_id()
    other = await view.history.open((await view.commit(new_id())).commit, ViewSpec())
    await other.exec(f"echo {said}")
    either = f"-name '*{other.id}*' -print -o -type f -exec grep -lF {said} {{}} +"
    assert (await view.exec(f"find / -xdev -not -path '/proc/*' \\( {either} \\)")).stdout == ""


async def test_a_command_that_takes_too_long_ends_its_box_and_no_file_is_lost(view):
    ended = await view.exec("(while :; do echo >> written; done) & echo mine > a; sleep 100", timeout_s=0.5)
    assert ended.exit_code == 124
    after = await view.exec("cat a; wc -c < written; sleep 0.2; wc -c < written")
    mine, once, again = after.stdout.split()
    assert (mine, once) == ("mine", again)
    assert (await view.commit(new_id())).changed.count == 2


async def test_nothing_is_written_after_the_end_of_a_turn_that_starts_processes_without_pause(view):
    start = "f() { while :; do (sleep 0.05 &); echo $RANDOM >> forks; done; }; f & f & f & f"
    for _ in range(5):
        await view.exec(f"({start}) > /dev/null 2>&1 & sleep 0.3")
        end = await view.commit(new_id())
        assert await view.history.read(end.commit, "forks") == (await view.exec("cat forks")).stdout.encode()
        await asyncio.sleep(0.1)
        assert await view.history.read(end.commit, "forks") == (await view.exec("cat forks")).stdout.encode()


async def test_a_command_that_comes_after_its_turn_does_nothing(view):
    machine = await view.history.running()
    late = {"view": view.id, "box": 1, "cwd": "/workspace", "env": {}, "timeout_s": None}
    await view.commit(new_id())
    with pytest.raises(TransientError, match="its box has ended"):
        await machine.run("touch late\0", None, **late)
    assert (await view.exec("ls")).stdout == ""
    with pytest.raises(TransientError, match="its box has ended"):
        await machine.run("touch late\0", None, **late)


async def test_a_helper_that_is_killed_at_the_end_of_a_commit_does_not_touch_the_next_turn(view):
    """F1 and F6. It was killed when the answer was there, and before it had cleared away what it had decided."""
    await view.exec("echo 1 > a; echo 1 > b")
    first = await view.commit(new_id())
    place = Path(view.history.machine.place) / "views" / view.id
    answer = json.loads((place / "view.json").read_text())["answers"][first.commit]
    decision = {"id": first.commit, "answer": answer, "beside": []}
    (place / "decision.json").write_text(json.dumps(decision))
    await view.exec("echo 2 > a; rm b")
    second = await view.commit(new_id())
    assert set(second.changed.first) == {"a", "b"}
    assert await view.history.read(second.commit, "a") == b"2\n"
    assert not (place / "decision.json").exists()


async def test_a_program_that_wants_too_much_memory_is_killed_alone(view):
    await view.exec("sleep 1000 > /dev/null 2>&1 & echo $! > /tmp/small")
    ended = await view.exec(
        f"python3 -c 'bytearray({MEMORY_MB} << 20)'; echo $?; kill -0 $(cat /tmp/small) && echo lives"
    )
    assert ended.stdout.split() == ["137", "lives"]


async def test_a_view_that_starts_threads_without_end_leaves_room_for_others(view):
    other = await view.history.open((await view.commit(new_id())).commit, ViewSpec())
    greedy = """
import threading, time
threading.stack_size(1 << 15)
started = 0
try:
    while True:
        threading.Thread(target=time.sleep, args=[1000], daemon=True).start()
        started += 1
except RuntimeError:
    print(started, flush=True)
    time.sleep(1000)
"""
    running = asyncio.create_task(view.exec(f"python3 -c '{greedy}'", timeout_s=20))
    await asyncio.sleep(10)
    assert (await other.exec("seq 100 | xargs -n 1 -P 100 echo | wc -l")).stdout == "100\n"
    ended = await running
    assert (ended.exit_code, int(ended.stdout) // 1000) == (124, 16)
    assert (await view.exec("echo lives")).stdout == "lives\n"


async def test_two_views_share_the_processors_equally(view):
    other = await view.history.open((await view.commit(new_id())).commit, ViewSpec())
    busy = "for i in $(seq $(($(nproc) * {}))); do timeout 3 bash -c 'while :; do :; done' & done; wait; "
    used = "grep -oP '(?<=usage_usec )\\d+' /sys/fs/cgroup/cpu.stat"
    one, two = await asyncio.gather(*(each.exec(busy.format(n) + used) for each, n in ((view, 1), (other, 5))))
    assert 0.7 < int(one.stdout) / int(two.stdout) < 1.4


async def test_a_program_may_open_as_many_files_as_in_docker(view):
    assert (await view.exec("ulimit -Sn; ulimit -Hn")).stdout.split() == ["1048576", "1048576"]


async def test_the_variables_of_a_command_are_on_no_disk(view):
    secret = new_id()
    running = asyncio.create_task(view.exec("echo ready > r; sleep 2; echo $SECRET", env={"SECRET": secret}))
    await asyncio.sleep(1)
    found = await view.history.machine.exec(f"grep -rlaF {secret} /mc/ /run /tmp; ps axww | grep -F {secret}")
    assert [line for line in found.stdout.splitlines() if "grep" not in line] == []
    assert (await running).stdout.strip() == secret


async def test_a_save_waits_until_nothing_is_asked_of_the_machine_but_not_for_ever(view, monkeypatch):
    saves = []
    machine = view.history.machine
    save = machine.save
    monkeypatch.setattr(machine, "save", lambda *given: saves.append(time.monotonic()) or save(*given))

    async def ask_for(seconds: float) -> float:
        await view.exec("echo $RANDOM$RANDOM > a")
        await view.commit(new_id())
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            await view.exec("true")
        return time.monotonic()

    await asyncio.sleep(1)  # The first save is over.
    saves.clear()
    monkeypatch.setattr(layers, "QUIET_S", 0.5)
    ended = await ask_for(2)
    assert not saves
    await asyncio.sleep(1)
    assert len(saves) == 1
    assert saves[0] > ended + 0.4
    monkeypatch.setattr(layers, "MOST_UNSAVED_S", 0.5)
    await ask_for(2)
    assert len(saves) == 2


async def test_a_save_and_a_copy_wait_for_each_other(view, monkeypatch, tmp_path):
    machine, running, together = view.history.machine, set(), []

    def slow(kind: str, work: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        async def run(*given: Any) -> Any:
            running.add(kind)
            await asyncio.sleep(0.2)
            together.append({*running})
            running.discard(kind)
            return await work(*given)

        return run

    monkeypatch.setattr(machine, "save", slow("save", machine.save))
    monkeypatch.setattr(machine, "download", slow("copy", machine.download))
    for _ in range(4):
        await view.exec("head -c 3000000 /dev/urandom > a; cp a b")
        end = await view.commit(new_id())
        await view.history.fetch(end.commit, None, tmp_path / end.commit)
    assert {frozenset(kinds) for kinds in together} == {frozenset(["save"]), frozenset(["copy"])}


class Starts:
    """Starts histories one after the other in the same record, as an item that goes on does."""

    def __init__(self, folder: Path) -> None:
        self.memory_mb = MEMORY_MB
        self.record = folder / "record"
        self.provider = this_machine.ThisMachine(folder / "machines")
        self.running: set[str] = set()
        self.saves: list[str] = []
        self.losses = 0

    def __call__(self) -> Layers:
        return Layers(
            folder=self.record,
            provider=self.provider,
            spec=lambda _: SandboxSpec(memory_mb=self.memory_mb),
            secrets=Secrets([]),
            repeat=repeat,
            saved=self.saves[-1] if self.saves else None,
            on_machine=lambda id, runs: self.running.add(id) if runs else self.running.discard(id),
            on_saved=lambda saved, _: self.saves.append(saved),
            on_lost=self._lost,
        )

    def _lost(self) -> None:
        self.losses += 1


async def test_with_other_settings_the_history_moves_to_another_machine(tmp_path):
    """F9. The commits keep their IDs, their files and the first of them."""
    start = Starts(tmp_path)
    history = start()
    (tmp_path / "given").mkdir()
    (tmp_path / "given" / "a").write_text("1")
    commits = [await history.begin(tmp_path / "given", new_id())]
    view = await history.open(commits[0], ViewSpec(writes=None))
    for number in range(5):
        await view.exec(f"echo {number} > b; head -c 2000000 /dev/zero | tr '\\0' {number} > large")
        commits.append((await view.commit(new_id())).commit)
    digests = [await history.digest(commit) for commit in commits]
    await history.close()
    start.memory_mb += 1
    history = start()
    assert await history.begin(tmp_path / "given", new_id()) == commits[0]
    assert all(await history.has(commits))
    assert len(start.running) == 1
    assert [await history.digest(commit) for commit in commits] == digests
    assert (await history.read(commits[2], "large"))[:3] == b"111"
    again = await history.open(commits[4], ViewSpec())
    assert (await again.exec("cat b; tail -c 2 large")).stdout == "3\n33"
    await history.close()
    assert not start.running


@pytest.mark.parametrize("asked", ["prepare", "make", "everything", "contents"])
async def test_a_machine_that_ends_before_it_has_the_history_is_replaced(tmp_path, monkeypatch, asked):
    """Nobody has worked on it, so this is no loss (F4), and it does not reach the pipeline."""
    ended, ask = [], layers._Machine.ask

    async def end(machine: layers._Machine, do: str, **arguments: Any) -> dict[str, Any]:
        if do == asked and not ended:
            ended.append(machine.sandbox.id)
            machine.sandbox.lose()
        return await ask(machine, do, **arguments)

    monkeypatch.setattr(layers._Machine, "ask", end)
    start = Starts(tmp_path)
    (tmp_path / "given").mkdir()
    (tmp_path / "given" / "a").write_text("1")
    history = start()
    first = await history.begin(tmp_path / "given", new_id())
    view = await history.open(first, ViewSpec(writes=None))
    await view.exec("cat a a > b")
    second = (await view.commit(new_id())).commit
    await history.close()
    assert len(ended) == (asked in ("prepare", "make"))
    ended.clear()
    start.memory_mb += 1  # Now its commits have to go over to another machine.
    history = start()
    assert await history.has([first, second]) == [True, True]
    assert (await (await history.open(second, ViewSpec())).exec("cat b")).stdout == "11"
    assert (len(ended), len(start.running), start.losses) == (1, 1, 0)
    await history.close()
    assert not start.running
