"""The rules of an item's history, for layers on a machine. It has to be one that nobody needs afterwards."""

import asyncio
import contextlib
import errno
import hashlib
import itertools
import json
import os
import subprocess
import threading
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

import minicomb
from minicomb.engine.files import layers
from minicomb.engine.files.history import Bring, ViewSpec, Write
from minicomb.engine.files.home import History
from minicomb.engine.files.store import name_of
from minicomb.engine.files.trees import new_id
from minicomb.engine.record.record import Record
from minicomb.engine.secrets import Secrets
from minicomb.errors import MinicombError, SandboxEnded, TransientError
from minicomb.protocols import SandboxSpec
from tests.support import fakes, this_machine
from tests.support.fakes import FakeSandbox, FakeSandboxProvider
from tests.support.history_rules import *  # noqa: F403
from tests.support.makers import Machines, repeat
from tests.support.random_history import work_at_random
from tests.support.twice import KEY, change
from tests.support.world import World

pytestmark = [
    pytest.mark.asyncio(loop_scope="module"),
    pytest.mark.skipif(not this_machine.is_ready(), reason="needs root on a machine that nobody needs afterwards"),
    pytest.mark.timeout(120),  # A machine with few processors needs almost half a minute for some.
]

MEMORY_MB = 2048


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def maker(tmp_path_factory):
    World(tmp_path_factory.mktemp("machines"))
    machines = Machines(FakeSandboxProvider(), SandboxSpec(memory_mb=MEMORY_MB))
    yield machines
    await machines.stop_all()


SECONDS = float(os.environ.get("MINICOMB_SECONDS", 4))


@pytest.mark.long
@pytest.mark.timeout(SECONDS + 200)
async def test_random_work_follows_the_rules(maker, tmp_path):
    print(await work_at_random(maker, tmp_path, int(os.environ.get("MINICOMB_SEED", 1)), SECONDS))


# What only a box can do, and the rules do not say


@pytest_asyncio.fixture(loop_scope="module")
async def view(maker, tmp_path):
    history = await maker.make(tmp_path / "record")
    view = await history.open(await history.begin(None, new_id()), ViewSpec(writes=None))
    view.history = history
    yield view
    await history.close()


async def test_a_view_does_not_see_the_history(view):
    place = view.history.views.machine.place
    seen = await view.exec(f"for name in {place} {place}.shown {place}.helper; do [ ! -e $name ] || echo $name; done")
    assert (seen.exit_code, seen.stdout) == (0, "")


async def test_a_view_sees_nothing_of_other_views_on_the_machine(view):
    """Also not where the provider keeps what their commands said."""
    said = new_id()
    other = await view.history.open((await view.commit(new_id())).commit, ViewSpec())
    await other.exec(f"echo {said}")
    # A file that has what was just said was just written. GitHub's machines have too many others to read them all.
    either = f"-name '*{other.id}*' -print -o -type f -mmin -10 -exec grep -lF {said} {{}} +"
    programs = "-path /proc -o -path /usr -o -path /opt"
    assert (await view.exec(f"find / -xdev \\( {programs} \\) -prune -o \\( {either} \\)")).stdout == ""


async def test_no_other_view_can_use_the_relay_of_an_agent(view, tmp_path):
    """It would spend with the agent's key. All views reach the machine, and the relay is there."""
    other = await view.history.open(view.at, ViewSpec())
    (tmp_path / "models").write_text("some/model")
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=tmp_path)) as service:
        threading.Thread(target=service.serve_forever, args=(0.01,), daemon=True).start()
        url = f"http://127.0.0.1:{service.server_port}"
        env = {"MODEL_URL": url, "MODEL_KEY": KEY, "MODEL_PROVIDER": "", "MODEL_COMPANY": ""}
        address: asyncio.Queue[str] = asyncio.Queue()
        agent = 'echo "$MODEL_URL/models $MODEL_KEY"; until [ -e go ]; do sleep 0.1; done; curl -s $MODEL_URL/models'
        agents = asyncio.create_task(view.exec(agent, env=env, relay="mark", on_output=address.put_nowait))
        url, key = (await address.get()).split()
        others = await other.exec(f"curl -s -m 5 {url}")
        await view.exec("touch go")
        assert (key, others.stdout, others.exit_code != 0) == ("none", "", True)
        assert (await agents).stdout.endswith("some/model")
        service.shutdown()


async def test_a_view_does_not_notice_that_others_open_and_close(view):
    """S10. The tar of Debian 12 fails if the ctime of a file changes while it reads, and `git diff-index` names it."""
    await view.exec("echo 1 > a")
    at, look = (await view.commit(new_id())).commit, "stat -c 'names %h, inode %i, ctime %z' a"
    before = (await view.exec(look)).stdout
    other = await view.history.open(at, ViewSpec())
    await other.exec("true")
    opened = (await view.exec(look)).stdout
    await other.close()
    await asyncio.sleep(1)
    assert [opened, (await view.exec(look)).stdout] == [before, before]


async def test_a_command_that_comes_after_its_reply_does_nothing(view):
    machine = await view.history.views.running()
    late = {"view": view.id, "box": 1, "cwd": "/workspace", "env": {}, "timeout_s": None, "relay": None}
    await view.commit(new_id())
    with pytest.raises(TransientError, match="its box has ended"):
        await machine.run("touch late\0", None, **late)
    assert (await view.exec("ls")).stdout == ""
    with pytest.raises(TransientError, match="its box has ended"):
        await machine.run("touch late\0", None, **late)
    at = (await view.commit(new_id())).commit
    for do, given in ("commit", {"id": new_id(), "keys": [], "memo": None}), ("move", {"to": at, "memo": None}):
        with pytest.raises(MinicombError, match="its reply has ended"):
            await machine.ask(do, view=view.id, box=1, known=[], **given)


async def test_a_save_has_every_commit_that_was_named_for_it(view, tmp_path):
    """F1 and F7. The first try waits for the disk, its connection breaks, and it is asked again."""
    machine, held = await view.history.views.running(), tmp_path / "held"
    slow = tmp_path / "bin" / "sync"
    slow.parent.mkdir()
    slow.write_text(f"#!/bin/bash\ntouch {held}\nwhile [ -e {held} ]; do sleep 0.01; done\n")
    slow.chmod(0o755)
    path = {"PATH": f"{slow.parent}:{os.environ['PATH']}"}
    first = asyncio.create_task(
        machine.sandbox.exec(layers.HELPER, stdin=layers._request("name_safe", {"commits": []}), env=path)
    )
    while not held.exists():
        await asyncio.sleep(0.01)
    await view.exec("touch a")
    made = (await view.commit(new_id())).commit
    second = asyncio.create_task(machine.ask("name_safe", commits=[made]))
    await asyncio.wait([second], timeout=2)  # It may wait for the first.
    while not first.done():
        held.unlink(missing_ok=True)
        await asyncio.sleep(0.01)
    assert made in (await second)["commits"]
    await machine.ask("name_safe", commits=[])  # Another try of the first that comes late.
    assert made in json.loads((machine.sandbox.place / "safe.json").read_text())


@pytest.mark.parametrize("how", ["it broke off", "a part got lost"])
async def test_an_upload_that_went_wrong_is_done_again_and_does_not_stay_on_the_disk(view, monkeypatch, how):
    """It may be as large as the workspace, and this may happen many times on one machine."""
    machine, at = await view.history.views.running(), (await view.commit(new_id())).commit
    upload = machine.sandbox.upload

    async def breaking(source: Path, target: str) -> None:
        monkeypatch.undo()
        if how == "a part got lost":
            next(source.iterdir()).unlink()
        await upload(source, target)
        if how == "it broke off":
            raise TransientError("the connection broke")

    monkeypatch.setattr(machine.sandbox, "upload", breaking)
    big = await change(view.history, at, Write("big", bytes(2 << 20)))
    assert (await (await view.history.open(big, ViewSpec())).exec("wc -c < big")).stdout == f"{2 << 20}\n"
    await asyncio.sleep(1)  # What is discarded is deleted in the background.
    left = await machine.sandbox.exec("cd /mc/; find . -path ./data -prune -o -size +1M -print")
    assert not left.stdout


async def test_a_file_may_hold_what_a_link_leads_to(view, tmp_path):
    """C1. Together, these files are too large to go along with the question."""
    (files := tmp_path / "files").mkdir()
    (files / "a").write_text("/etc/hostname")
    (files / "b").symlink_to("/etc/hostname")
    (files / "large").write_bytes(b"x" * 1_500_000)
    commit = await change(view.history, (await view.commit(new_id())).commit, Bring(files, "."))
    assert (await (await view.history.open(commit, ViewSpec())).exec("cat a")).stdout == "/etc/hostname"


async def test_what_stays_beside_a_commit_can_change_without_changing_a_commit(view, tmp_path):
    """C1. The commit has a file `d` that the view does not see, so the `d/x` of the reply stays beside it (W4)."""
    at = await change(view.history, (await view.commit(new_id())).commit, Write("d", b"1"))
    other = await view.history.open(at, ViewSpec(sees=(), writes=("d/*", "z")))
    await other.exec("mkdir d; echo 1 > d/x; cp d/x z")
    await other.commit(new_id())
    assert (await other.exec("echo 2 >> d/x; cat z")).stdout == "1\n"


async def test_a_build_notices_a_file_that_the_reply_changed_and_changed_back(view):
    """W8. The reply left `a` newer than what it built, and the next one finds it older."""
    await view.exec("echo 1 > a")
    await view.commit(new_id())
    await view.exec("echo 2 > a; cp a /tmp/built; sleep 0.05; echo 1 > a")
    await view.commit(new_id())
    assert not (await view.exec("[ a -nt /tmp/built ]")).exit_code


async def test_a_build_still_notices_a_new_content_after_a_move_to_a_commit_that_has_it_too(view):
    """W8. The second of these commits has its own time for `a`, which is before the build."""
    history = view.history
    first = await change(history, await history.begin(None, new_id()), Write("a", b"1"))
    ends = [await change(history, first, Write("a", b"2")) for _ in range(2)]
    other = await history.open(first, ViewSpec())
    await other.exec("cp a built")
    for end in ends:
        await other.commit(new_id())
        await other.move(end)
    assert not (await other.exec("[ a -nt built ]")).exit_code


async def test_a_build_still_notices_a_new_content_when_the_view_is_laid_out_twice(view):
    """Because the helper was killed on the way, which is what `shows` tells the next one."""
    history = view.history
    first = await change(history, await history.begin(None, new_id()), Write("a", b"1"))
    end = await change(history, first, Write("a", b"2"))
    other = await history.open(first, ViewSpec())
    await other.exec("cp a built")
    await other.commit(new_id())
    await other.move(end)
    await other.exec("true")
    await other.commit(new_id())
    about = Path(history.views.machine.place) / "views" / other.id / "view.json"
    about.write_text(json.dumps({**json.loads(about.read_text()), "shows": None}))
    assert not (await other.exec("[ a -nt built ]")).exit_code


async def test_neither_a_view_nor_a_commit_has_a_copy_of_a_file_that_did_not_change(view, tmp_path):
    """C11."""
    (tmp_path / "large").write_bytes(os.urandom(4 << 20))
    history = view.history
    at = await change(history, await history.begin(None, new_id()), Bring(tmp_path / "large", "large"))
    for _ in range(3):
        other = await history.open(at, ViewSpec(writes=None))
        await other.exec("cat large >> /dev/null; echo >> small")
        at = (await other.commit(new_id())).commit
    used = subprocess.check_output(["du", "-sk", Path(history.views.machine.place).parent])
    assert int(used.split()[0]) < 2 * 4096


async def test_no_save_has_a_commit_without_the_one_before_it(view):
    """F1. On a machine from such a save, nobody can open it, and nobody sends the other one."""
    history, at = view.history, (await view.commit(new_id())).commit
    place = Path(history.views.machine.place)
    with open(f"{place}.helper/minicomb/engine/files/on_machine.py", "a") as helper:
        helper.write("\nadd = MC.add\nMC.add = lambda *commit: (add(*commit), time.sleep(1))\n")
    first = await change(history, at, Write("a", b"1"))
    second = await change(history, first, Write("a", b"2"))
    opening = asyncio.create_task(history.open(second, ViewSpec()))
    while len([*(place / "commits").iterdir()]) == 1:
        await asyncio.sleep(0.01)
    history.views.save_soon()
    await history.views._saving
    safe = json.loads((place / "safe.json").read_text())
    await opening
    assert first in safe or second not in safe


@pytest.mark.parametrize("ends", ["during the next try", "during its upload"])
async def test_files_that_travel_again_are_not_deleted_by_the_try_before(view, monkeypatch, ends):
    """F6. The connection breaks, and the machine goes on with what it was asked."""
    history, sandbox = view.history, (await view.history.views.running()).sandbox
    with open(f"{sandbox.place}.helper/minicomb/engine/files/on_machine.py", "a") as helper:
        helper.write("\nkeep = MC.keep\nMC.keep = lambda *file: (time.sleep(1), keep(*file))\n")
    execute, first = sandbox.exec, []

    async def breaking(command: str, *, stdin: str, **given: Any) -> object:
        if '"do": "take"' in stdin and not first:
            first.append(asyncio.create_task(execute(command, stdin=stdin, **given)))
            await asyncio.sleep(0.5)
            raise TransientError("the connection broke")
        return await execute(command, stdin=stdin, **given)

    async def upload(source: Path, target: str) -> None:
        if first and ends == "during its upload":  # What `tar` then says is no `TransientError`.
            (folder := Path(target.replace("/mc", str(sandbox.place)))).mkdir(parents=True)
            await first[0]
            assert folder.exists()
        await real_upload(source, target)

    real_upload = sandbox.upload
    monkeypatch.setattr(sandbox, "upload", upload)
    monkeypatch.setattr(sandbox, "exec", breaking)
    at, large = (await view.commit(new_id())).commit, [Write(name, name.encode() * (1 << 20)) for name in ("a", "b")]
    both = await change(history, at, *large)
    try:
        assert (await (await history.open(both, ViewSpec())).exec("ls")).stdout == "a\nb\n"
    finally:
        await first[0]


KILLED_AT = """
import signal
FILES = "rename link symlink remove mkdir rmdir truncate utime setxattr removexattr"
STEPS = {"open", "subprocess.Popen", *(f"os.{do}" for do in FILES.split())}
def kill_at_a_step(do):
    real = globals()[do]
    def killed(**given):
        mark = given["spec"]["evidence"][0][0] if do == "open_view" else given.get("view") or [*given["commits"]][0]
        asked = f"{TOP}/kill/{do}-{mark}"
        if not os.path.exists(asked):
            return real(**given)
        step, none = open(asked).read().split()
        left = int(step)
        os.unlink(asked)
        def count(event, args):
            nonlocal left
            if event in STEPS and not (event == "open" and args[1] in ("r", "rb", None)):
                left -= 1
                if not left:
                    os.kill(os.getpid(), signal.SIGKILL)
        sys.addaudithook(count)
        answer = real(**given)
        if left > 0 and do != "run":
            count("os.rename", None)  # Everything is done, but nobody hears of it.
        if left > 0:
            left = 0
            os.mkdir(f"{TOP}/kill/{none}")  # There is no such step.
        return answer
    globals()[do] = OPERATIONS[do] = killed
for do in ("open_view", "run", "commit", "take", "move", "close"):
    kill_at_a_step(do)
"""


@pytest.mark.long
@pytest.mark.timeout(600)
@pytest.mark.parametrize("killed", ["even", "odd"])
@pytest.mark.parametrize("at_steps", ["even", "odd"])  # Apart, so that CI can give them to different machines.
async def test_a_helper_may_be_killed_at_each_step_of_its_work(maker, tmp_path, killed, at_steps):
    """F1 and F6: whatever it was doing, asking again gives what it would have given, and so do the replies after it.

    Each try kills every second operation, so what one leaves behind meets one that nobody kills."""
    operations = range(killed == "odd", 11, 2)
    for name, content in {"d/a": "1", "d/b": "1", "gone/x": "1", "gone/y": "1", "keep": "1", "e/f": "1"}.items():
        (tmp_path / "given" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "given" / name).write_text(content)
    history = await maker.make(tmp_path / "record")
    first = await history.begin(tmp_path / "given", new_id())
    place = Path((await history.views.running()).sandbox.place)
    (place / "kill").mkdir()
    with open(f"{place}.helper/minicomb/engine/files/on_machine.py", "a") as helper:
        helper.write(KILLED_AT)

    async def work(step: int | None) -> tuple[list[Any], list[int]]:
        """Four replies, of which nothing runs in one. The `operations` are killed at this step. Say what came of the
        replies, and which operations had such a step."""
        seen, numbers, asked, none = [], itertools.count(), [], {}

        def doing(do: str, key: str) -> None:
            number = next(numbers)
            if step and number in operations:
                asked.append(place / "kill" / f"{do}-{key}")
                none[number] = place / "kill" / new_id()
                asked[-1].write_text(f"{step} {none[number].name}")

        async def run(command: str) -> None:
            doing("run", view.id)
            try:
                said = await view.exec(command)
            except TransientError:  # Whoever runs it is told, and tries again.
                said = await view.exec(command)
            seen.append(said.stdout)

        async def commit() -> str:
            doing("commit", view.id)
            end = await view.commit(new_id())
            names = [sorted(some.first) for some in (end.changed, end.put_back, end.left_out)]
            seen.append([*names, await history.files(end.commit)])
            return end.commit

        mark = new_id()
        doing("open_view", mark)
        view = await history.open(first, ViewSpec(writes=("d/", "gone/", "new", "e"), evidence=((mark,),), name=mark))
        await run("for f in d/a new keep s; do echo 2 > $f; done; rm -r gone e; echo 2 > e")
        end = await commit()
        await run(
            "cat d/a s keep e new; ls; mkdir gone; for f in d/b gone/x; do echo 3 > $f; done; echo 3 >> s; mv new d"
        )
        end = await commit()
        landed = new_id()
        doing("take", landed)
        await change(history, end, Write("keep", b"4"), Write("other", b"4"), id=landed)
        doing("move", view.id)
        await view.move(landed)
        await commit()
        await run("cat d/* s other keep gone/x; ls; echo 5 > d/c; rm d/a")
        await commit()
        doing("close", view.id)
        await view.close()
        assert not (place / "views" / view.id).exists()
        assert not Path(f"/run/netns/{view.id}").exists()
        assert not Path(f"/sys/fs/cgroup/mc/{view.id}").exists()
        assert not any(path.exists() for path in asked), "it was never asked for"
        return seen, [number for number, path in none.items() if not path.exists()]

    right, _ = await work(None)
    steps = Counter[int]()

    async def every_eighth(first: int) -> None:
        for step in itertools.count(first, 8):
            seen, had_it = await work(step)
            assert seen == right, f"step {step} of the operations {had_it}"
            if not had_it:
                return
            steps.update(had_it)

    await asyncio.gather(*map(every_eighth, range(1 if at_steps == "odd" else 2, 9, 2)))
    assert all(steps[number] >= (3 if at_steps == "odd" else 2) for number in operations), (
        f"this tests too little: {steps}"
    )
    await history.close()


async def test_a_program_that_wants_too_much_memory_is_killed_alone(view):
    """Files in `/dev/shm` are memory too, and leave half of it to the programs."""
    await view.exec("sleep 1000 > /dev/null 2>&1 & echo $! > /tmp/small; cat /dev/zero > /dev/shm/big")
    ended = await view.exec(
        f"python3 -c 'bytearray({MEMORY_MB} << 20)'; echo $?; kill -0 $(cat /tmp/small) && echo lives"
    )
    assert ended.stdout.split() == ["137", "lives"]


async def test_a_view_that_starts_threads_without_end_leaves_room_for_others(view):
    other = await view.history.open((await view.commit(new_id())).commit, ViewSpec())
    greedy = """
import threading, time
time.sleep(1.5)  # On Sail, all boxes together may start 1,024 threads, until it notices the first box after a second.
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
    started = asyncio.get_running_loop().create_future()
    running = asyncio.create_task(view.exec(f"python3 -c '{greedy}'", on_output=started.set_result))
    assert int(await started) // 1000 == 16
    assert (await other.exec("seq 100 | xargs -n 1 -P 100 echo | wc -l")).stdout == "100\n"
    running.cancel()
    await asyncio.wait([running])
    assert (await view.exec("echo lives")).stdout == "lives\n"


async def test_a_folder_that_an_earlier_reply_left_moves_file_by_file(view):
    """OverlayFS could note that it was renamed, but nobody here would read that. So it refuses, and `mv` copies."""
    await view.exec("mkdir d; echo 1 > d/a; echo 1 > d/b")
    before = (await view.commit(new_id())).commit
    renamed = await view.exec("""python3 -c "import os; os.rename('d', 'e')" """)
    assert "cross-device" in renamed.stderr
    assert not (await view.exec("mv d e && echo 2 > e/a")).exit_code
    end = await view.commit(new_id())
    assert [end.added.first, end.deleted.first] == [("e/a", "e/b"), ("d/a", "d/b")]
    for at, seen in (before, "d/a:1\nd/b:1\n"), (end.commit, "e/a:2\ne/b:1\n"):
        assert (await (await view.history.open(at, ViewSpec())).exec("grep -r . | sort")).stdout == seen


async def test_a_second_name_of_a_file_is_another_file_after_the_reply(view):
    """W6. For OverlayFS, both came from the same file, and `cp` would refuse to copy one to the other."""
    await view.exec("echo 1 > a")
    reader = await view.history.open((await view.commit(new_id())).commit, ViewSpec(writes=("a",)))
    await reader.exec("ln a b")
    assert (await reader.commit(new_id())).left_out.first == ("b",)
    assert (await reader.exec("echo 2 > b; cat a; cp b a && cat a")).stdout == "1\n2\n"
    await reader.exec("ln -f b a")
    end = await reader.commit(new_id())
    await reader.exec("echo 3 > b")
    assert await view.history.read(end.commit, "a") == b"2\n"


async def test_reading_many_small_files_is_one_journey(view, monkeypatch):
    """One after the other, or all at once."""
    await view.exec("mkdir d e; for i in $(seq 40); do echo d$i > d/$i; echo e$i > e/$i; done")
    at = (await view.commit(new_id())).commit
    journeys, bring = [], view.history.views.bring

    async def count(files: Any) -> None:
        journeys.append(files)
        await bring(files)

    monkeypatch.setattr(view.history.views, "bring", count)
    for number in range(1, 41):
        assert await view.history.read(at, f"d/{number}") == f"d{number}\n".encode()
    assert len(journeys) == 1
    await asyncio.gather(*(view.history.read(at, f"e/{number}") for number in range(1, 41)))
    assert len(journeys) == 2


async def test_what_is_too_deep_for_a_commit_is_not_lost_in_silence(view):
    """W1. Whether the commit has the file or `left_out` names it is left open."""
    deep = "import os\nfor _ in range(50): os.mkdir('d' * 100); os.chdir('d' * 100)\nopen('deep', 'w').close()"
    assert not (await view.exec(f'echo 1 > a; python3 -c "{deep}"')).exit_code
    end = await view.commit(new_id())
    assert end.changed.count + end.left_out.count == 2
    assert await view.history.read(end.commit, "a") == b"1\n"


async def test_two_views_share_the_processors_equally(view):
    """Without that, five programs would get five times as much as one."""
    other = await view.history.open((await view.commit(new_id())).commit, ViewSpec())
    used = []
    for each, programs in (view, "1"), (other, "1 2 3 4 5"):
        await each.exec(f"for i in {programs}; do taskset -c 0 bash -c 'while :; do :; done' > /dev/null 2>&1 & done")
    for _ in range(2):
        await asyncio.sleep(1)
        used += [int(Path(f"/sys/fs/cgroup/mc/{each.id}/cpu.stat").read_text().split()[1]) for each in (view, other)]
    assert 0.5 < (used[2] - used[0]) / (used[3] - used[1]) < 2


async def test_a_call_that_comes_after_the_end_of_a_history_does_nothing(maker, tmp_path):
    """The next history may use the same folder already, and nobody would stop a machine that starts now."""
    record = tmp_path / "record"
    history = await maker.make(record)
    at = await history.begin(None, new_id())
    await history.close()
    before = [*record.rglob("*")]
    for call in history.begin(record, new_id()), history.open(at, ViewSpec()):
        with pytest.raises(asyncio.CancelledError):
            await call
    assert not history.views.machine and [*record.rglob("*")] == before


async def test_a_privileged_view_can_do_what_docker_needs(view):
    """And its box ends as any other. That Docker itself runs in one, only a real machine shows."""
    here = "mount -t tmpfs none /mnt && mkdir /sys/fs/cgroup/a && echo 1000000 > /sys/fs/cgroup/a/memory.max; echo $?; "
    around = "df --output=target /var/lib/docker | tail -1; echo 1 > /proc/sys/net/ipv4/ip_forward && echo set"
    free = await view.history.open((await view.commit(new_id())).commit, ViewSpec(privileged=True))
    for _ in range(2):
        assert (await free.exec(here + around)).stdout.split() == ["0", "/var/lib/docker", "set"]
        await free.exec("mkdir /run/docker && touch /run/docker.pid; echo kept > /var/lib/docker/image; sleep 1000 &")
        await free.commit(new_id())
    assert (await free.exec("ls -d /mnt/* /run/docker*; cat /var/lib/docker/image")).stdout == "kept\n"
    failed, *rest = (await view.exec(here + around)).stdout.split()
    assert failed == "32" and rest in ([], ["/"]), "a machine with Docker has the folder, but not as a view's own"
    await free.close()
    assert not Path(f"/sys/fs/cgroup/mc/{free.id}").exists()


async def test_a_device_that_a_privileged_view_leaves_does_not_change_a_commit(view):
    """C1. Linux has one list of such devices, so they do not end with a box."""
    free = await view.history.open((await view.commit(new_id())).commit, ViewSpec(writes=None, privileged=True))
    find = "mknod /dev/loop-control c 10 237; at=$(losetup --find | cut -d ' ' -f 1); mknod $at b 7 ${at#/dev/loop}"
    made = await free.exec(f"truncate -s 1M image; {find} && losetup $at image && echo $at")
    device = made.stdout.strip()
    assert device, made.stderr  # Any other one may belong to the computer on which the tests run.
    again = f"mknod {device} b 7 {device.removeprefix('/dev/loop')}"
    try:
        commit = (await free.commit(new_id())).commit
        assert (await free.exec(f"{again}; echo changed > {device} && sync")).exit_code == 0
    finally:
        await free.exec(f"{again}; losetup -d {device}")
    other = await view.history.open(commit, ViewSpec())
    assert (await other.exec("head -c 7 image | tr -d '\\0'")).stdout == ""


async def test_a_command_may_kill_every_other_process_of_its_box(view):
    """S7."""
    ended = await view.exec("sleep 100 & pkill sleep; kill -9 -1; sleep 1; echo goes on", timeout_s=20)
    assert (ended.exit_code, ended.stdout) == (0, "goes on\n")


async def test_linux_refuses_what_it_does_not_keep_apart_for_views(view):
    """S4. The ports of the machine itself, the keys of root, and the log, in the order of the calls."""
    wide = "l.syscall(41, ctypes.c_uint64(40 | 1 << 32), 1, 0)"  # Linux only reads the lower half.
    asks = f"l.socket(40, 1, 0), {wide}, l.syscall(250, 0, -4, 1), l.klogctl(10, None, 0)"
    asked = await view.exec(f"python3 -c 'import ctypes; l = ctypes.CDLL(None); print({asks})'")
    assert asked.stdout == "-1 -1 -1 -1\n"


async def test_a_view_in_a_container_may_not_ask_linux_for_more_than_docker_allows(view):
    """S4. These tests run in a namespace of processes, as a container does. In the order of the calls: `unshare` and
    `clone` with a new user, `bpf`, `perf_event_open`, `userfaultfd` and `io_uring_setup`."""
    asks = (
        "(272, 1 << 28), (56, 1 << 28 | 17, 0, 0, 0, 0), (321, 0, 0, 0), (298, 0, 0, -1, -1, 0), (323, 1), (425, 0, 0)"
    )
    asked = await view.exec(
        "python3 -c 'import ctypes, os; l = ctypes.CDLL(None, use_errno=True)\n"
        f"for ask in {asks}:\n    if l.syscall(*ask) == 0: os._exit(0)\n    print(ctypes.get_errno())'"
    )
    assert asked.stdout.split() == ["1"] * 6, asked.stderr
    started = 'import subprocess, threading; threading.Thread(target=print).start(); subprocess.run(["true"])'
    assert (await view.exec(f"python3 -c '{started}'")).exit_code == 0, "threads and programs still start"
    clone3 = "import ctypes; l = ctypes.CDLL(None, use_errno=True); l.syscall(435, 0, 0); print(ctypes.get_errno())"
    assert (await view.exec(f'python3 -c "{clone3}"')).stdout == f"{errno.ENOSYS}\n", "so programs take `clone`"


async def test_a_folder_to_read_may_have_any_name(view, tmp_path):
    """S6."""
    (tmp_path / "given").mkdir()
    (tmp_path / "given/a").write_text("1")
    name = 'a,b:c\\d"e' + "f" * 200
    other = await view.history.open((await view.commit(new_id())).commit, ViewSpec(reading={name: tmp_path / "given"}))
    assert (await other.exec("ls /reading; cat /reading/*/a")).stdout == f"{name}\n1"


async def test_a_reply_may_leave_folders_deeper_than_a_path_can_say(view):
    """W1. A program that calls itself makes them quickly. What is in them is not kept."""
    deep = "import os\nfor _ in range(1500): os.mkdir('deep'); os.chdir('deep')\nopen('a', 'w').close()"
    await view.exec(f'echo 1 > a; python3 -c "{deep}"')
    assert (await view.commit(new_id())).changed.first == ("a",)


async def test_a_program_may_open_as_many_files_as_in_docker(view):
    assert (await view.exec("ulimit -Sn; ulimit -Hn")).stdout.split() == ["1048576", "1048576"]


async def test_the_variables_of_a_command_are_on_no_disk(view):
    secret = new_id()
    running = asyncio.create_task(view.exec("echo ready > r; sleep 2; echo $SECRET", env={"SECRET": secret}))
    await asyncio.sleep(1)
    found = await view.history.views.machine.exec(f"grep -rlaF {secret} /mc/ /run /tmp; ps axww | grep -F {secret}")
    assert [line for line in found.stdout.splitlines() if "grep" not in line] == []
    assert (await running).stdout.strip() == secret


async def test_a_save_waits_until_nothing_is_asked_of_the_machine_but_not_for_ever(view, monkeypatch):
    saves = []
    machine = view.history.views.machine
    save = machine.save
    monkeypatch.setattr(machine, "save", lambda *given: saves.append(time.monotonic()) or save(*given))

    async def ask_for(seconds: float) -> float:
        await view.exec("echo $RANDOM$RANDOM > a")
        await view.commit(new_id())
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            await view.exec("true")
        return time.monotonic()

    async def all_is_saved() -> None:
        while view.history.views._saving:
            await asyncio.sleep(0.01)

    await all_is_saved()
    saves.clear()
    monkeypatch.setattr(layers, "QUIET_S", 1)
    ended = await ask_for(3)
    assert not saves
    await all_is_saved()
    assert len(saves) == 1
    assert saves[0] > ended + 0.5
    monkeypatch.setattr(layers, "MOST_UNSAVED_S", 0.5)
    await ask_for(3)
    assert len(saves) == 2


async def test_saves_take_at_most_a_tenth_of_the_time(view, monkeypatch):
    sandbox, saves = view.history.views.machine, []
    save = sandbox.save

    async def slow(*given: Any) -> str:
        began = time.monotonic()
        await asyncio.sleep(0.05)
        saved = await save(*given)
        saves.append((began, time.monotonic()))
        return saved

    await asyncio.sleep(1)  # The first save is over.
    monkeypatch.setattr(sandbox, "save", slow)
    monkeypatch.setattr(layers, "SAVE_PAUSE", 9)
    until = time.monotonic() + 4
    while time.monotonic() < until or len(saves) < 2:
        await view.exec("echo $RANDOM$RANDOM > a")
        await view.commit(new_id())
    for (began, ended), (again, _) in itertools.pairwise(saves):
        assert again - ended >= 8.9 * (ended - began)


async def test_a_save_and_a_copy_wait_for_each_other(view, monkeypatch, tmp_path):
    machine, running, together = view.history.views.machine, set(), []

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


async def test_a_command_that_the_machine_does_not_answer_ends(view, monkeypatch):
    machine = view.history.views.machine
    monkeypatch.setattr(layers, "SAVE_LIMIT_S", 1)
    with monkeypatch.context() as patch:
        patch.setattr(layers, "HELPER", "sleep 60")
        ask = layers._Machine.ask
        patch.setattr(layers._Machine, "ask", lambda *given, **named: patch.undo() or ask(*given, **named))
        async with asyncio.timeout(20):
            with pytest.raises(TransientError, match="did not run to its end"):
                await view.exec("true", timeout_s=0.1)
    assert (await view.exec("echo goes on")).stdout == "goes on\n"
    assert view.history.views.machine is machine


class Starts:
    """Starts histories one after the other in the same record, as an item that goes on does."""

    def __init__(self, folder: Path) -> None:
        self.memory_mb = MEMORY_MB
        self.keys: list[str] = []
        self.record = folder / "record"
        World(folder)
        self.provider = FakeSandboxProvider()
        self.running: set[str] = set()
        self.saves: list[tuple[str, str]] = []
        self.losses: list[str] = []

    def __call__(self, **others: Any) -> History:
        return History(
            folder=self.record,
            provider=self.provider,
            spec=lambda: SandboxSpec(memory_mb=self.memory_mb),
            secrets=Secrets(self.keys),
            repeat=repeat,
            saved=self.saves[-1] if self.saves else None,
            on_machine=lambda id, runs: self.running.add(id) if runs else self.running.discard(id),
            on_saved=lambda save, settings, _: self.saves.append((save, settings)),
            on_lost=self.losses.append,
            **others,
        )


async def test_with_other_settings_the_history_moves_to_another_machine(tmp_path, monkeypatch):
    """F9. The commits keep their IDs, their files and the first of them."""
    start, create, specs = Starts(tmp_path), FakeSandboxProvider.create, []

    async def noted(self: FakeSandboxProvider, spec: SandboxSpec) -> FakeSandbox:
        specs.append(spec)
        return await create(self, spec)

    monkeypatch.setattr(FakeSandboxProvider, "create", noted)
    history = start()
    (tmp_path / "given").mkdir()
    (tmp_path / "given" / "a").write_text("1")
    commits = [await history.begin(tmp_path / "given", new_id())]
    view = await history.open(commits[0], ViewSpec(writes=None))
    for number in range(5):
        await view.exec(f"echo {number} > b; head -c 2000000 /dev/zero | tr '\\0' {number} > large-file")
        commits.append((await view.commit(new_id())).commit)
    files = [await history.tree(commit) for commit in commits]
    await history.close()
    start.memory_mb += 1
    history = start()
    assert await history.begin(tmp_path / "given", new_id()) == commits[0]
    assert all(await history.has(commits))
    assert len(start.running) == 1
    assert [await history.tree(commit) for commit in commits] == files
    assert (await history.read(commits[2], "large-file"))[:3] == b"111"
    again = await history.open(commits[4], ViewSpec())
    assert (await again.exec("cat b; tail -c 2 large-file")).stdout == "3\n33"
    await history.close()
    start.keys = ["large-file"]
    history = start()  # The last save is still that of the machine with the old ones.
    view = await history.open(commits[4], ViewSpec(writes=None))
    assert not history.views.machine.spec.saved
    assert all(spec.setup.startswith(layers.SETUP) for spec in specs), "also the one that only reads the old save"
    await view.exec("touch c")
    assert [*await history.tree((await view.commit(new_id())).commit)] == ["a", "b", "large-file", "c"]
    await history.close()
    assert not start.running
    assert os.listdir(tmp_path / "machines" / "saves") == [start.saves[-1][0]]


async def test_without_a_save_a_folder_can_be_read_that_has_a_new_key(tmp_path):
    """`KEPT_S`: such an item starts from nothing, and takes in its own files again too."""
    start = Starts(tmp_path)
    for name, content in ("docs", KEY), ("given", "1"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "a").write_text(content)
    spec = ViewSpec(writes=None, reading={"docs": tmp_path / "docs"})
    for start.keys in ([], [KEY]):
        history = start()
        try:
            async with asyncio.timeout(20):
                view = await history.open(await history.begin(tmp_path / "given", new_id()), spec)
                assert (await view.exec("cat a /reading/docs/a")).stdout == "1" + Secrets(start.keys).clean(KEY)
                await view.exec("touch b")
                await view.commit(new_id())
        finally:
            await history.close()
        await start.provider.forget(start.saves[-1][0])


async def test_a_content_is_gone_also_if_a_link_leads_to_the_same_text(tmp_path, monkeypatch):
    """F1 and R3."""
    start = Starts(tmp_path)
    history = start()
    view = await history.open(await history.begin(None, new_id()), ViewSpec(writes=None))
    await view.exec("ln -s v1 link")
    saved = (await view.commit(new_id())).commit
    await history.close()
    history = start()
    view = await history.open(saved, ViewSpec(writes=None))
    await view.exec("echo -n v1 > file")
    monkeypatch.setattr(layers, "QUIET_S", 100)
    lost = (await view.commit(new_id())).commit
    history.views.machine.lose()
    await history.close()
    history = start()
    assert await history.has([saved, lost]) == [True, False]
    await history.close()


@pytest.mark.parametrize("asked", ["prepare", "contents"])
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
    assert len(ended) == (asked == "prepare")
    ended.clear()
    start.memory_mb += 1  # Now its commits have to go over to another machine.
    history = start()
    assert await history.has([first, second]) == [True, True]
    assert (await (await history.open(second, ViewSpec())).exec("cat b")).stdout == "11"
    assert (len(ended), len(start.running), start.losses) == (1, 1, [])
    await history.close()
    assert not start.running


async def test_a_machine_that_cannot_be_noted_is_stopped(tmp_path, monkeypatch):
    """F9. Such as with a full disk here. Nobody would know of it."""
    start = Starts(tmp_path)
    monkeypatch.setattr(start, "running", frozenset())  # Nothing can be added.
    history = start()
    with pytest.raises(AttributeError):
        await history.open(await history.begin(None, new_id()), ViewSpec())
    assert [sandbox.stopped for sandbox in fakes.current.sandboxes] == [True]
    await history.close()


async def test_an_error_when_a_save_is_noted_counts_as_a_loss(tmp_path, monkeypatch):
    """Such as a full disk here. Nobody waits for a save, so otherwise the item would go on without any."""
    start = Starts(tmp_path)
    monkeypatch.setattr(start, "saves", ())  # Nothing can be appended.
    history = start()
    view = await history.open(await history.begin(None, new_id()), ViewSpec(writes=None))
    await view.exec("touch a")
    made = asyncio.create_task(view.commit(new_id()))
    while not start.losses:
        await asyncio.sleep(0.01)
    assert start.losses == ["'tuple' object has no attribute 'append'"]
    await history.close()
    await asyncio.wait({made})


async def test_contents_stay_here_when_a_save_could_not_be_noted(tmp_path, monkeypatch):
    """F7."""
    start = Starts(tmp_path)
    history = start()
    first = await history.begin(None, new_id())
    second = await change(history, first, Write("a", b"1"))
    view = await history.open(second, ViewSpec(writes=None))
    await view.exec("touch b")
    with monkeypatch.context() as patch:
        patch.setattr(start, "saves", ())  # Nothing can be appended.
        made = asyncio.create_task(view.commit(new_id()))
        while not start.losses:
            await asyncio.sleep(0.01)
        await history.close()
    await asyncio.wait({made})
    assert await start().has([second]) == [True]


async def test_a_save_that_does_not_end_is_tried_again(tmp_path, monkeypatch):
    save, tries = FakeSandbox.save, []

    async def stuck_at_first(*given: Any) -> str:
        tries.append(given)
        if len(tries) == 1:
            await asyncio.sleep(60)
        return await save(*given)

    monkeypatch.setattr(FakeSandbox, "save", stuck_at_first)
    monkeypatch.setattr(layers, "SAVE_LIMIT_S", 1)
    start = Starts(tmp_path)
    history = start()
    view = await history.open(await history.begin(None, new_id()), ViewSpec(writes=None))
    await view.exec("touch a")
    made = (await view.commit(new_id())).commit
    async with asyncio.timeout(30):
        await history.close()
    assert (len(tries), len(start.saves)) == (2, 1)
    history = start()
    assert await history.has([made]) == [True]
    await history.close()


async def test_an_older_save_that_cannot_be_deleted_holds_up_no_newer_one(tmp_path, monkeypatch):
    start = Starts(tmp_path)
    failures = []
    history = start(on_unsaved=failures.append)
    view = await history.open(await history.begin(None, new_id()), ViewSpec(writes=None))
    monkeypatch.setattr(start.provider, "forget", lambda saved: asyncio.sleep(60))
    monkeypatch.setattr(layers, "STOP_LIMIT_S", 1)
    monkeypatch.setattr(layers, "QUIET_S", 0)
    monkeypatch.setattr(layers, "SAVE_PAUSE", 0)
    async with asyncio.timeout(60):
        for number in range(1, 4):
            await view.exec(f"touch {number}")
            made = (await view.commit(new_id())).commit
            while len(start.saves) < number:
                await asyncio.sleep(0.01)
    monkeypatch.setattr(layers, "LAST_SAVE_LIMIT_S", 0.1)
    monkeypatch.setattr(layers, "STOP_LIMIT_S", 5)
    await history.close()
    assert not failures, "all is saved"
    history = start()
    assert await history.has([made]) == [True]
    await history.close()


async def test_what_comes_during_a_save_is_not_in_it(tmp_path, monkeypatch):
    """F2 and F7. A reply that ends then gets another save, and what was made here stays here until one has it."""
    start = Starts(tmp_path)
    history = start()
    first = await history.begin(None, new_id())
    view = await history.open(first, ViewSpec(writes=None))
    save, saves = FakeSandbox.save, asyncio.Queue()

    async def slow(*given: Any) -> str:
        saved = await save(*given)
        saves.put_nowait(may_end := asyncio.Event())
        await may_end.wait()
        return saved

    async def reply() -> str:
        await view.exec("echo >> a")
        return (await view.commit(new_id())).commit

    monkeypatch.setattr(FakeSandbox, "save", slow)
    replies = [await reply()]
    may_end = await saves.get()
    replies.append(await reply())
    may_end.set()
    may_end = await saves.get()
    here = await change(history, first, Write("b", b"2"))
    await history.open(here, ViewSpec())
    may_end.set()
    await history.close()
    history = start()
    assert await history.has([*replies, here]) == [True] * 3
    assert await history.read(here, "b") == b"2"
    await history.close()


async def test_nothing_counts_that_was_being_written_when_a_save_began(tmp_path):
    """F1. On the disk of the new machine, it may be empty."""
    start = Starts(tmp_path)
    history = start()
    view = await history.open(await history.begin(None, new_id()), ViewSpec(writes=None))
    await view.exec("echo 1 > a")
    reply = (await view.commit(new_id())).commit
    await history.close()
    (tmp_path / "machines/saves" / start.saves[-1][0] / "data" / name_of(hashlib.sha256(b"2\n").hexdigest())).touch()
    view = await (history := start()).open(reply, ViewSpec(writes=None))
    await view.exec("echo 2 > a")
    reply = (await view.commit(new_id())).commit
    assert (await (await history.open(reply, ViewSpec())).exec("cat a")).stdout == "2\n"
    await history.close()


@pytest.mark.parametrize("is_heard", [True, False])
async def test_the_disk_of_a_machine_that_was_killed_has_the_last_reply(tmp_path, monkeypatch, is_heard):
    """V3. With Docker, a save is the disk itself, so the next machine finds more there than the last save had: here a
    reply, of whose commit this computer may not have heard."""
    start, spec = Starts(tmp_path), ViewSpec(writes=None, name="author")
    start.provider.saves_in_place = True
    history = start()
    first = await history.begin(None, new_id())
    view = await history.open(first, spec)
    await view.exec("echo 1 > a")
    await view.commit(new_id(), ["one"])
    while not start.saves:
        await asyncio.sleep(0.01)
    monkeypatch.setattr(layers, "QUIET_S", 100)
    machine, ask = history.views.machine, layers._Machine.ask

    async def killed(self: layers._Machine, do: str, **arguments: Any) -> dict[str, Any]:
        said = await ask(self, do, **arguments)
        if do == "commit":
            start.saves.append((await machine.save("/mc", 0), start.saves[-1][1]))
            machine.lose()
            if not is_heard:
                raise SandboxEnded("this sandbox has ended")
        return said

    await view.exec("echo 2 | tee a > /root/session; rm -rf /run")  # The next start needs nothing that is the agent's.
    with monkeypatch.context() as patch:
        patch.setattr(layers._Machine, "ask", killed)
        made = asyncio.create_task(view.commit(second := new_id(), ["one", "two"]))
        while not made.done() and not start.losses:
            await asyncio.sleep(0.01)
    await history.close()
    await asyncio.wait({made})
    history = start()
    again = await history.open(first, spec)
    assert (again.at, again.memo) == (second, ["one", "two"])
    assert await history.read(second, "a") == b"2\n"
    assert (await again.exec("cat a /root/session")).stdout == "2\n2\n"
    await history.close()


async def test_a_reply_leaves_the_list_of_commits_alone_that_a_save_may_be_copying(tmp_path, monkeypatch):
    """F2. With Modal and Sail, a save could else name a commit that it lacks, and nobody could go on with it."""
    start = Starts(tmp_path)
    history = start()
    view = await history.open(await history.begin(None, new_id()), ViewSpec(writes=None, name="author"))
    await view.exec("echo 1 > a")
    await view.commit(new_id(), ["one"])
    while not start.saves:
        await asyncio.sleep(0.01)
    monkeypatch.setattr(layers, "QUIET_S", 100)
    names = history.views.machine.place / "safe.json"
    before = names.read_text()
    await view.exec("echo 2 > a")
    await view.commit(new_id(), ["one", "two"])
    assert names.read_text() == before
    await history.close()


async def test_a_download_that_broke_off_takes_no_room_on_the_machine(tmp_path, monkeypatch):
    start = Starts(tmp_path)
    history = start()
    view = await history.open(await history.begin(None, new_id()), ViewSpec(writes=None))
    await view.exec("head -c 2000000 /dev/zero > large")
    made = (await view.commit(new_id())).commit
    download, tries = FakeSandbox.download, []

    async def breaks_off(self: FakeSandbox, source: str, target: Path) -> None:
        tries.append(source)
        if len(tries) == 1:
            raise TransientError("the connection was lost")
        await download(self, source, target)

    monkeypatch.setattr(FakeSandbox, "download", breaks_off)
    assert len(await history.read(made, "large")) == 2_000_000
    assert (len(tries), os.listdir(f"{history.views.machine.place}.helper/out")) == (2, [])
    await history.close()


@pytest.mark.parametrize("lacking", ["safe.json", "data/*", "commits/*", "the list"])
async def test_a_save_that_lacks_something_is_neither_used_nor_emptied(tmp_path, monkeypatch, lacking):
    """F2. With Docker, the next machine works in the save itself."""
    start = Starts(tmp_path)
    history = start()
    view = await history.open(await history.begin(None, new_id()), ViewSpec(writes=None))
    await view.exec("echo 1 > a; echo 2 > b")
    reply = (await view.commit(new_id())).commit
    await history.close()
    save = tmp_path / "machines/saves" / start.saves[-1][0]
    if lacking == "the list":
        (save / "safe.json").write_text("false")
    else:
        next(save.glob(lacking)).unlink()
    found, stop = [], FakeSandbox.stop

    async def look(self: FakeSandbox) -> None:
        found.append({path.relative_to(self.place) for path in self.place.rglob("*")})
        await stop(self)

    monkeypatch.setattr(FakeSandbox, "stop", look)
    history = start()
    with pytest.raises(MinicombError, match="the save "):
        await history.has([reply])
    await history.close()
    assert found[0] == {path.relative_to(save) for path in save.rglob("*")}


async def test_a_machine_whose_disk_is_full_counts_as_lost(world):
    disk = world.folder / "machines"
    disk.mkdir()
    small = f"truncate -s 200M {disk}.img && mkfs.ext4 -q {disk}.img && mount -o loop {disk}.img {disk}"
    subprocess.run(small, shell=True, check=True)

    @minicomb.step
    async def pipeline(ws):
        await minicomb.Agent("logger").work(ws, "Make notes.", writes="notes/")

    def logger(reply):
        for number in range(1000):
            reply.write(f"notes/{number}.md", "Herons wade.")
        if len(world.replies("logger")) == 1:
            with (reply.folder / "run.log").open("wb", buffering=0) as log:
                for size in 1 << 20, 1 << 12, 1:  # A large write can fail while there is still room for a small one.
                    with contextlib.suppress(OSError):
                        while True:
                            log.write(bytes(size))

    world.agent("logger", logger)
    try:
        item = await world.run_one(pipeline)
    finally:
        subprocess.run(["umount", "--lazy", disk], check=True)
    assert len(item.files) == 1000, item.reason
    [lost] = [event.data["error"] for event in Record(world.out).events() if event.kind == "machine_lost"]
    assert lost == "its disk of 0.2 GB is full, and 'run.log' has 0.2 GB of that"
