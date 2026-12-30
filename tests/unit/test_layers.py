"""The rules of an item's history, for layers on a machine. It has to be one that nobody needs afterwards."""

import asyncio
import os
from pathlib import Path

import pytest
import pytest_asyncio

from minicomb.engine.history import ViewSpec, new_id
from minicomb.engine.layers import Layers
from minicomb.errors import TransientError
from minicomb.protocols import SandboxSpec
from tests.support import this_machine
from tests.support.history_rules import *  # noqa: F403
from tests.support.makers import Machines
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


async def test_a_program_that_wants_too_much_memory_is_killed_alone(view):
    await view.exec("sleep 1000 > /dev/null 2>&1 & echo $! > /tmp/small")
    ended = await view.exec(
        f"python3 -c 'bytearray({MEMORY_MB} << 20)'; echo $?; kill -0 $(cat /tmp/small) && echo lives"
    )
    assert ended.stdout.split() == ["137", "lives"]


async def test_two_views_share_the_processors_equally(view):
    other = await view.history.open((await view.commit(new_id())).commit, ViewSpec())
    busy = "for i in $(seq $(($(nproc) * {}))); do timeout 3 bash -c 'while :; do :; done' & done; wait; "
    used = "grep -oP '(?<=usage_usec )\\d+' /sys/fs/cgroup/cpu.stat"
    one, two = await asyncio.gather(*(each.exec(busy.format(n) + used) for each, n in ((view, 1), (other, 5))))
    assert 0.7 < int(one.stdout) / int(two.stdout) < 1.4


async def test_the_variables_of_a_command_are_on_no_disk(view):
    secret = new_id()
    running = asyncio.create_task(view.exec("echo ready > r; sleep 2; echo $SECRET", env={"SECRET": secret}))
    await asyncio.sleep(1)
    found = await view.history.machine.exec(f"grep -rlaF {secret} /mc/ /run /tmp; ps axww | grep -F {secret}")
    assert [line for line in found.stdout.splitlines() if "grep" not in line] == []
    assert (await running).stdout.strip() == secret
