"""A run that is killed, stopped or loses its machine at any moment, and the next one, which goes on from there."""

import asyncio
import contextlib
import hashlib
import itertools
import json
import os
import random
import resource
import shutil
import signal
import sys
import threading
import time

import pytest

from minicomb import LLM, Agent, Reject, Rubric, check, step, verify
from minicomb.engine.call import current_call
from minicomb.engine.context import save_reply, saved_call
from minicomb.engine.inputs import Entry
from minicomb.engine.kept import Kept
from minicomb.engine.record import Record, is_record, open_record
from minicomb.engine.runner import How, resume, run_pipeline
from minicomb.engine.store import Store, copy_file
from minicomb.harbor import solve
from tests.support import this_machine
from tests.support.world import KEY, World, score, write_files

pytestmark = pytest.mark.filterwarnings("ignore:This process .* is multi-threaded:DeprecationWarning")

WRITES = {"open", "os.link", "os.mkdir", "os.remove", "os.rename", "os.rmdir", "os.symlink", "shutil.rmtree"}


def pipeline_in(world):
    """Two equal loops of two attempts, and a step that is saved whole. `work.log` in the world's folder gets a line
    for each attempt and for the step."""
    log = world.folder / "work.log"

    def work(name):
        with log.open("a") as lines:
            lines.write(f"{name}\n")
        return len(log.read_text().splitlines())

    @step
    async def draft(ws):
        async def loop(mine, start):
            for attempt in range(start.attempts if start else 0, 2):
                number = work("attempt")
                await mine.write("draft.md", f"by {number}" if not attempt else await mine.read("draft.md") + ", twice")
                await save_reply(mine, attempt + 1, "")

        await saved_call("writer.work", ws, {}, loop)

    @step
    async def publish(ws):
        work("publish")
        await ws.write("page.md", f"The key is {KEY}.")
        await ws.remove("draft.md")

    @step
    async def pipeline(ws):
        forks = [ws.fork() for _ in range(2)]
        for fork in forks:
            await draft(fork)
        await ws.copy("draft.md", of=forks[1])
        await publish(ws)
        return [await fork.read("draft.md") for fork in forks]

    return pipeline


def in_a_process(work):
    """Do `work` in a copy of this process, and return its exit code, or less than 0 for the signal that ended it."""
    if child := os.fork():
        return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    try:
        work()
        os._exit(0)
    except BaseException:
        sys.excepthook(*sys.exc_info())
    finally:
        os._exit(1)


def die():
    os.kill(os.getpid(), signal.SIGKILL)


def killed(world, moment, files):
    """Run the pipeline in a process that dies when it writes to the record for the `moment`-th time. Return whether it
    got that far."""
    writes = itertools.count(1)

    def watch(event, arguments):
        in_record = event in WRITES and any(str(world.out) in str(argument) for argument in arguments[:2])
        if in_record and next(writes) == moment:
            die()

    def run():
        sys.addaudithook(watch)
        asyncio.run(world.run_one(pipeline_in(world), files))

    return in_a_process(run) == -signal.SIGKILL


@pytest.mark.timeout(200)
def test_a_run_that_is_killed_at_any_write_goes_on_from_there(world):
    given = {"given.md": KEY}
    for moment in itertools.count(1):
        world = World(world.folder.parent / f"killed at {moment}")
        world.folder.mkdir()
        if not killed(world, moment, given):
            break
        assert not [path for path in world.out.rglob("*") if path.is_file() and KEY.encode() in path.read_bytes()]

        if not is_record(world.out):  # Nobody deletes what a killed start left, because it could be someone's own.
            world.out = world.folder / "another record"
        item = asyncio.run(world.run_one(pipeline_in(world), given))

        assert item.files == {"page.md": "The key is [secret].", "given.md": "[secret]"}
        assert len({*item.value}) == 2 and all(draft.endswith(", twice") for draft in item.value), (moment, item)
        calls = [call.name for call in open_record(world.out).item("item").kept.calls.values()]
        assert calls == ["writer.work", "writer.work", "publish"]
        done = (world.folder / "work.log").read_text().splitlines()
        assert len(done) <= 5 + 1, (moment, done, "only the work that was interrupted is done again")
        assert not [*world.out.rglob(".*"), *world.out.rglob("history/work/*")], "nothing unfinished is left"
    assert moment > 50


def test_a_full_disk_leaves_nothing_half_there(tmp_path):
    store = Store(tmp_path / "history")
    store.prepare()
    (tmp_path / "file").write_bytes(os.urandom(3 << 20))
    os.link(tmp_path / "file", tmp_path / "second name")  # So the store has to copy it.
    before = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (1 << 20, before[1]))
    try:
        with pytest.raises(OSError):
            store.keep(tmp_path / "file", "ab" * 32)
        with pytest.raises(OSError):
            store.add("1", " " * (3 << 20))
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, before)

    assert not store.has("1") and not store.place("ab" * 32).exists()


BIRDS = "heron", "owl", "wren"


def paid_pipeline_in(world):
    """A session that a step drives, a loop that is always rejected, three loops at once, a command, a judge, trials,
    and a step that is saved whole. Each time that something is paid for, `work.log` gets the place of the call, and
    which of its replies that was."""
    log = world.folder / "work.log"

    async def work():
        call = current_call()
        while not call.key:
            call = call.around
        with log.open("a") as lines:
            lines.write(f"{call.step}/{call.name} {len(call.replies) + 1}\n")
        await asyncio.sleep(random.uniform(0, 0.02))

    @check(writes="seen.txt")
    async def two_lines(ws):
        found = len((await ws.read("draft.md")).split())
        await ws.write("seen.txt", f"{found} lines")
        if found < 2:
            yield f"draft.md has {found} lines and needs 2"

    @check
    async def never(ws):
        await asyncio.sleep(random.uniform(0, 0.1))
        yield f"nobody believes {await ws.read('doubts.md')}"

    @step(writes="draft.md")
    async def draft(ws):
        await Agent("writer").work(ws, "Write draft.md.", until=[two_lines], attempts=9, writes="draft.md")

    @step(writes="refused.md")
    async def contradicted(ws):
        try:
            await Agent("doubter").work(ws, "Write doubts.md.", until=[never], attempts=2)
        except Reject as rejection:
            await ws.copy("doubts.md", "refused.md", of=rejection.version)

    @step(writes="doubts.md")
    async def talk(ws):
        session = Agent("doubter").session(ws)
        return [await session.say("Write doubts.md."), await session.say("And again.")]

    @step
    async def publish(ws):
        await work()
        await ws.write("page.md", await ws.read("all.txt"))

    @step(input="./")
    async def pipeline(ws):
        said, _ = await asyncio.gather(talk(ws.at("talk")), contradicted(ws.at("doubt")))
        await asyncio.gather(*(draft(ws.at(bird)) for bird in BIRDS))
        await ws.run(f"echo pipeline/run 1 >> '{log}'; cat */draft.md */refused.md > all.txt", writes="all.txt")
        judged = await verify(ws, [Rubric(LLM("judge"), {"clear": "It is clear."}, sees="all.txt")])
        trials = await solve(ws, Agent("solver"), times=2)
        await publish(ws)
        return [said, judged.passed, trials.passes]

    def due(reply):
        """How many lines a file has after this reply. An agent looks at what an interrupted reply left, and does not
        add it again."""
        call = current_call()
        while not call.key:
            call = call.around
        return 2 if "And again." in reply.message else len(call.replies) + 1

    async def writer(reply):
        await work()
        lines = reply.read("draft.md").split() if reply.exists("draft.md") else []
        if len(lines) < due(reply):
            lines.append(f"{reply.read('bird.txt')}-{len(lines) + 1}")
            reply.write("draft.md", " ".join(lines) + "\n")

    async def doubter(reply):
        await work()
        told = reply.read("doubts.md") if reply.exists("doubts.md") else ""
        if told.count("?") < due(reply):
            reply.write("doubts.md", "Is an owl a bird? " + told)
        return reply.read("doubts.md")

    async def judge(request):
        await work()
        return {"clear": score(1, ("all.txt", "heron-1"))}

    async def trial(run):
        await work()
        return 1

    world.agent("writer", writer)
    world.agent("doubter", doubter)
    world.agent("solver")
    world.llm("judge", judge)
    world.trials(trial)
    return pipeline


def kept_in(world):
    items = Record(world.out).state().items
    return items["item"].kept if items else Kept()


def last_save(world):
    """The folder in which the provider keeps the last save, or none."""
    if save := kept_in(world).save:
        return world.folder / "machines/saves" / save.id


def note_what_is_there(world):
    """Write into `work.log` how many replies of each call never have to be paid for again: those whose commit has all
    its contents, in the record or in the last save."""
    folder = world.out / "items/item/history"
    commits = {path.stem: json.loads(path.read_text()) for path in folder.glob("commits/*.json")}
    save = last_save(world)
    held = json.loads((save / "safe.json").read_text()) if save and save.exists() else ()

    def contents(commit):
        return {file[1] for file in commits[commit]["changed"].values() if file and file[3] is None}

    in_save = {hash for commit in held if commit in commits for hash in contents(commit)}

    def is_there(commit):
        here = commit in commits and all(Store(folder).place(it).exists() for it in contents(commit) - in_save)
        return here and (not (parent := commits[commit]["parent"]) or is_there(parent))

    there, whole = {}, {commit for commit in commits if is_there(commit)}
    for call in kept_in(world).calls.values():
        if left := call.left_with(whole):
            # A service that was cut off has only started.
            there[f"{call.step}/{call.name}"] = len(left.replies) or int(left.outcome != "cut off")
    with (world.folder / "work.log").open("a") as lines:
        lines.write(f"there {json.dumps(there)}\n")


def go_on(world, how, after_s, saves):
    """Run the pipeline in a process of its own, and break it off after so many seconds, if it has not ended by then.
    Without `saves`, none gets finished before that. Whenever it breaks off, `work.log` gets what is there."""

    async def run():
        if not saves:
            world.may_save.clear()
        pipeline = paid_pipeline_in(world)
        start = run_pipeline(pipeline, [Entry(folder=world.items / "item")], world.out, world.settings)
        if is_record(world.out):
            start.close()
            start = resume(world.out, {"item": How(pipeline, world.settings)})
        running = asyncio.ensure_future(start)
        if how != "kill":
            await asyncio.wait([running], timeout=after_s)
            if not running.done() and how == "lose":
                world.lose_machines()
                note_what_is_there(world)
            elif not running.done():
                running.cancel()
            world.may_save.set()
        with contextlib.suppress(asyncio.CancelledError):
            await running

    def work():
        if how == "kill":  # From a thread, so that it can come in the middle of anything.
            timer = threading.Timer(after_s, die)
            timer.daemon = True
            timer.start()
        asyncio.run(run())

    code = in_a_process(work)
    assert code in (0, -signal.SIGKILL), "see above for what it raised"
    if not has_ended(world):
        note_what_is_there(world)


def has_ended(world):
    items = Record(world.out).state().items
    return bool(items and items["item"].ended)


def check_work(world):
    """Nothing is paid for again that was in the record, and on the machine, when the item broke off. Return how often
    it did."""
    there, broken = {}, 0
    log = (world.folder / "work.log").read_text().splitlines()
    for line in log:
        place, _, told = line.partition(" ")
        if place == "there":
            there, broken = json.loads(told), broken + 1
        else:
            assert int(told) > there.get(place, 0), (line, there, log)
    return broken


@pytest.mark.timeout(3600)
@pytest.mark.parametrize("history", ["copies", *(["layers"] if this_machine.is_ready() else [])])
def test_an_item_that_breaks_off_again_and_again_ends_as_if_it_had_not(world, history):
    """With another MINICOMB_SEED and more MINICOMB_BREAKS, it looks further."""
    seed = int(os.environ.get("MINICOMB_SEED", 1))
    breaks = int(os.environ.get("MINICOMB_BREAKS", 4 if history == "layers" else 12))  # Real machines take longer.
    choose = random.Random(seed)

    def new_world(name):
        new = World(world.folder.parent / f"{history}-{name}")
        new.folder.mkdir()
        new.history = history
        write_files(new.items / "item", {f"{bird}/bird.txt": bird for bird in BIRDS})
        return new

    first = new_world("whole")
    began = time.monotonic()
    asyncio.run(run_pipeline(paid_pipeline_in(first), [Entry(folder=first.items / "item")], first.out, first.settings))
    whole_s = time.monotonic() - began
    whole = first.outcomes()["item"]
    assert whole.status == "done", whole.reason
    assert whole.files["page.md"].split()[:3] == ["heron-1", "heron-2", "owl-1"]

    broken = items = 0
    while broken < breaks:
        items += 1
        world = new_world(items)
        # A command that is killed after the item has ended leaves its lock file, and maybe a machine, to the next one.
        while not has_ended(world) or kept_in(world).machines or [*world.out.glob(".running-*")]:
            if world.out.exists() and not is_record(world.out):  # Nobody deletes what a killed start left.
                world.out = world.out.with_name(f"{world.out.name}+")
            go_on(world, choose.choice(["kill", "stop", "lose"]), choose.uniform(0, whole_s), choose.random() < 0.7)
            if choose.random() < 0.1 and (gone := last_save(world)) and not has_ended(world):
                shutil.rmtree(gone) if gone.is_dir() else gone.unlink(missing_ok=True)
                note_what_is_there(world)
        broken += check_work(world)
        assert world.outcomes()["item"] == whole, (seed, items)
        assert not [path for path in world.out.rglob(".*") if "history" not in path.parts], "nothing unfinished is left"
        assert not kept_in(world).machines
    print(f"{broken} breaks in {items} items")


def test_a_content_that_another_process_keeps_meanwhile_is_not_replaced(tmp_path, monkeypatch):
    """F1. The next save may name it, and what would replace it is not on the disk yet."""
    store, first = Store(tmp_path / "store"), hashlib.sha256(b"1").hexdigest()
    store.prepare()

    def copy(source, to):
        copy_file(source, to)
        store.place(first).write_text("the other one")

    monkeypatch.setattr("minicomb.engine.store.copy_file", copy)
    (tmp_path / "a").write_text("1")
    (tmp_path / "b").hardlink_to(tmp_path / "a")
    store.keep(tmp_path / "a", first)
    assert store.place(first).read_text() == "the other one"
    assert not [*(tmp_path / "store/work").iterdir()]
