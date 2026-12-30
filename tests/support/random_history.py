"""Random work on one item, done in a real history and in the model at once.

The work is a list of steps, which are plain data. Whatever a step does is drawn from its own numbers and from what is
there when it runs. So the same steps do the same again, and still make sense when some of them are left out: that is
how a failure is made smaller.
"""

from __future__ import annotations

import asyncio
import copy
import itertools
import json
import os
import random
import re
import shlex
import tempfile
import time
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from minicomb import patterns
from minicomb.engine.history import Bring, Change, CommitId, Copy, Reading, Remove, ViewSpec, Write
from minicomb.engine.history import View as RealView
from minicomb.engine.home import History
from minicomb.errors import FileProblem
from tests.support import model
from tests.support.model import File, Link, Patterns, Tree
from tests.support.twice import KEY, LEFT, Item, Maker, View, cut_off, lay_out, left_running, look_at, repeat, unpack

type Step = dict[str, Any]
"""One step. `random_step` says which there are."""

PARTS = ["a", "b", "c", "d", "a.md", "b.md"]
ODD_PARTS = ["x y", "\udcff", "é\n", "[a]", "-r", "$HOME", ".hidden", "a'b\"", "\U0001f41d"]


# What to do


def random_step(chance: random.Random, depth: int = 0) -> Step:
    """A `line` has steps of its own and lands, a `view` has turns and lands, and those of one step run at once."""
    kind = chance.choices(["calls", "change", "look", "back"], [6, 1.5, 1.5, 0 if depth else 1])[0]
    step: Step = {"do": kind, "seed": _seed(chance)}
    if kind == "calls":
        count = chance.choice([1, 2, 2, 3, 4] if depth == 0 else [1, 2])
        step["calls"] = [_random_call(chance, depth) for _ in range(count)]
        if depth == 0:
            step["crash"] = [round(chance.random(), 2) for _ in range(chance.choice([0, 0, 0, 1, 3]))]
            step["lose"] = round(chance.random() * 2, 2) if chance.random() < 0.04 else None
    return step


def _random_call(chance: random.Random, depth: int) -> Step:
    call: Step = {"seed": _seed(chance), "lands": chance.random() < 0.8}
    if depth < 2 and chance.random() < 0.25:
        call["steps"] = [random_step(chance, depth + 1) for _ in range(chance.randint(1, 3))]
        return call
    turns = chance.choice([1, 1, 2, 3])
    call["turns"] = [
        {
            "acts": [_seed(chance) for _ in range(chance.choice([0, 1, 3, 6, 10]))],
            "cut": chance.choice(["too long", "cancelled"]) if chance.random() < 0.15 else None,
            "evidence": _seed(chance) if chance.random() < 0.5 else None,
        }
        for _ in range(turns)
    ]
    return call


def _seed(chance: random.Random) -> int:
    return chance.randrange(10**6)


def some_name(chance: random.Random, there: Tree) -> str:
    """The name of a file or folder that is there, or a new one."""
    known = sorted({*there, *(folder for name in there for folder in model.around(name))})
    if known and chance.random() < 0.6:
        return chance.choice(known)
    return "/".join(
        chance.choice(PARTS if chance.random() < 0.9 else ODD_PARTS) for _ in range(chance.choice([1, 1, 2, 2, 3]))
    )


def some_patterns(chance: random.Random, there: Tree, most: int = 3) -> Patterns:
    def one() -> str:
        name = some_name(chance, there)
        folder, _, last = name.rpartition("/")
        forms = [name, name, f"{name}/", f"{folder or name}/", f"{folder}/*".lstrip("/"), f"**/{last}", "*.md", "w*"]
        return chance.choice(["", "", "", "", "!"]) + chance.choice(forms)

    return patterns.checked([one() for _ in range(chance.randint(0 if chance.random() < 0.1 else 1, most))])


def some_spec(chance: random.Random, there: Tree) -> dict[str, Any]:
    folders = sorted({folder for name in there for folder in model.around(name)})
    folder = chance.choice(folders) if folders and chance.random() < 0.2 else "."
    there = model.inside(there, folder)
    return {
        "sees": None if chance.random() < 0.5 else some_patterns(chance, there),
        "writes": None if chance.random() < 0.15 else some_patterns(chance, there),
        "evidence": [some_patterns(chance, there, 2) for _ in range(chance.choice([0, 0, 1, 2]))],
        "folder": folder,
    }


def some_change(chance: random.Random, there: Tree, others: Mapping[CommitId, Tree], folder: Path) -> Change:
    """What the pipeline's own code does. `folder` is an empty one of this computer."""
    kind = chance.choice(["write", "write", "copy", "copy from", "bring", "remove"])
    name = some_name(chance, there)
    if kind == "write":
        return Write(name, chance.choice([b"", b"%d" % _seed(chance), f"{KEY}!".encode()]))
    if kind == "remove":
        return Remove(some_patterns(chance, there, 2))
    if kind == "bring":
        lay_out({"a": File(b"%d" % _seed(chance)), "d/b": File(b"x", True), "d/l": Link("../a")}, folder / "x")
        return Bring(folder / "x" / chance.choice([".", "a", "d", "d/l"]), name)
    of = chance.choice(list(others)) if kind == "copy from" else None
    return Copy(some_name(chance, others[of] if of else there), chance.choice([name, name, name, "."]), of)


def some_act(chance: random.Random, there: Tree, own_system: bool) -> tuple[str, str | None]:
    """One thing that an agent does, in bash. The second value is the file that a process then goes on writing."""
    name, other = some_name(chance, there), some_name(chance, there)
    one, two, text = quoted(name), quoted(other), f"{_seed(chance)}"
    room = f"mkdir -p {quoted(name.rpartition('/')[0] or '.')}"
    # Links that lead away lead to what nobody has, because without a system of its own a view could reach it.
    targets = [other, f"../{other}", f"../../{other}", name.rpartition("/")[2], "/nowhere/x", "none/none"]
    # Nothing can be written through the last one. A file with a key in its name is only in the table: the rules do not
    # say what becomes of all its relations to a file that has the name without the key.
    targets += [f"{KEY}/x", *(["/workspace/a", "/tmp", "..", "."] if own_system else [])]
    target = quoted(chance.choice(targets), "")
    write = f"[ -p {one} ] || echo {text}"  # To write into a pipe would wait for a reader.
    acts = [
        f"{room}; {write} > {one}",
        f"{room}; {write} > {one}",
        f"{write} >> {one}",
        f"rm -rf {one}",
        f"rm -rf {one}; {room}; echo {text} > {one}",
        f"rm -rf {one}; mkdir -p {one}; echo {text} > {one}/a",
        f"mkdir -p {one}",
        f"mv {one} {two}",
        f"mv -T {one} {two}",
        f"timeout 5 cp -a {one} {two}",
        f"cp -a {one} t && rm -rf {one} && mv -T t {one}",
        f"{room}; ln -sfn {target} {one}",
        f"rm -rf {one}; {room}; ln -s {target} {one}",
        f"ln {one} {two}",
        f"ln -f {one} {two} && [ -f {two} ] && echo {text} >> {two}",
        f"[ -f {one} ] && echo -n {text} | dd of={one} bs=1 seek={chance.randrange(9)} conv=notrunc status=none",
        f"[ -f {one} ] && truncate -s {chance.randrange(9)} {one}",
        f"chmod {chance.choice(['+x', '-x', '600', '755', '444'])} {one}",
        f"[ -f {one} ] && cp -p {one} t && echo {text} > {one}; touch -r t {one}; rm -f t",
        f"touch -h {one}",
        f"{room}; mkfifo {one}",
        f"{room}; {write}{KEY}y > {one}",
        f"[ -f {one} ] && head -c 200000 /dev/zero | tr '\\0' {text[0]} > {one}",
        f"find . -type f -name '*{chance.choice('abcd')}*' -exec rm {{}} +",
        "writer",
    ]
    act = chance.choice(acts)
    if act == "writer":
        file = f"w{_seed(chance)}"
        return f"echo {file} 0 > {file}; {left_running(f'echo {file} $((++i)) > {file}', chance.choice([*LEFT]))}", file
    return act, None


def quoted(name: str, before: str = "./") -> str:
    """A name for bash, whatever is in it."""
    if name.isprintable():
        return shlex.quote(before + name)
    return "$'" + "".join(rf"\x{byte:02x}" for byte in model.as_bytes(before + name)) + "'"


# Doing it


class Work:
    """One item on which steps are done."""

    def __init__(self, maker: Maker, record: Path) -> None:
        self.maker, self.record = maker, record
        self.done: list[Step] = []
        self.count: Counter[str] = Counter()
        self.story: list[str] = []
        """What was done, for a person who reads about a failure."""
        self.known: list[CommitId] = []
        """The commits from before this step, in an order that is the same when the steps are done again."""
        self._local = Path(tempfile.mkdtemp(dir=record.parent))

    async def begin(self) -> None:
        names = ["a", "b.md", "a.md", "c/a", "c/b/a", "c/b/b.md", "d/a.md", "d/c/b", "d/c/d", "c/\udcff"]
        self.first: Tree = {
            name: File(name.encode(errors="replace"), index % 4 == 0) for index, name in enumerate(names)
        }
        self.first |= {"d/l": Link("c"), "l": Link("c/a")}
        self.item = Item(await self._make())
        self.main = await self.item.begin(self.first)

    async def _make(self) -> History:
        return Insistent(await self.maker.make(self.record), self.count)

    async def step(self, step: Step) -> None:
        self.done.append(step)
        self.known = sorted(self.item.trees, key=lambda commit: _in_words(self.item.trees[commit]))
        crashing = asyncio.create_task(self._crash(step.get("crash") or []))
        working = asyncio.create_task(self._step(self.main, step))
        try:
            if self.maker.lose and step.get("lose") is not None:
                await asyncio.wait([working], timeout=step["lose"])
                if not working.done():
                    return await self._lose(working)
            self.main = await working
        finally:
            for task in (working, crashing):
                task.cancel()
            await asyncio.gather(working, crashing, return_exceptions=True)

    async def _crash(self, delays: list[float]) -> None:
        for delay in delays if self.maker.crash else []:
            await asyncio.sleep(delay)
            await self.maker.crash(self.item.history.whole)
            self.count["helpers killed"] += 1

    async def _lose(self, working: asyncio.Task[CommitId]) -> None:
        """F1 to F4: a new machine has all that the last save held, and whatever else it has is whole."""
        saved = await self.maker.lose(self.item.history.whole)
        await asyncio.wait([working], timeout=0.2)
        assert not working.done() or not working.exception(), f"F4: {working}"
        await self.item.history.close()
        working.cancel()
        await asyncio.gather(working, return_exceptions=True)
        self.item.history = await self._make()
        assert await self.item.begin(self.first) in self.item.trees
        made = list(self.item.trees)
        here = {commit for commit, there in zip(made, await self.item.history.has(made), strict=True) if there}
        assert not {commit for commit in saved if commit in made} - here, "the last save held a commit that is gone"
        for commit in made:
            if commit not in here:
                del self.item.trees[commit]
        for commit in list(self.item.trees)[-20:]:
            await self.item.check(commit)
        self.main = next((commit for commit in reversed(saved) if commit in here), next(iter(self.item.trees)))
        self.count["machines lost"] += 1

    async def _step(self, at: CommitId, step: Step) -> CommitId:
        chance = random.Random(step["seed"])
        self.count[step["do"]] += 1
        match step["do"]:
            case "calls":
                return await self._calls(at, step["calls"], chance)
            case "change":
                return await self._change(at, chance)
            case "back":
                return chance.choice(self.known)
            case _:
                await self._look(at, chance)
                return at

    async def _calls(self, base: CommitId, calls: list[Step], chance: random.Random) -> CommitId:
        """All from one commit and at once. They land in a random order, each as soon as those before it have."""
        order = chance.sample(range(len(calls)), len(calls))
        turns = [asyncio.Event() for _ in range(len(calls) + 1)]
        turns[0].set()
        onto = base

        async def one(call: Step, place: int) -> None:
            nonlocal onto
            end, only, folder, view = await self._call(base, call)
            await turns[place].wait()
            if view:  # What the others did meanwhile changed nothing in it.
                await view.check()
                await view.close()
            if call["lands"]:
                self.story.append(f"land what changed from {base[:4]} to {end[:4]} on {onto[:4]}, {only=} {folder=}")
                try:
                    onto = await self.item.land(onto, base, end, only=only, folder=folder)
                    self.count["landed"] += 1
                except model.Busy:
                    self.count["conflicts"] += 1
            turns[place + 1].set()

        async with together() as start:
            for call, place in zip(calls, order, strict=True):
                start(one(call, place))
        return onto

    async def _call(self, base: CommitId, call: Step) -> tuple[CommitId, Patterns, str, View | None]:
        """Where its line ends, what of it lands, and its view, if it has one."""
        chance = random.Random(call["seed"])
        there = self.item.trees[base]
        if "steps" in call:
            self.count["lines in lines"] += 1
            end = base
            for step in call["steps"]:
                end = await self._step(end, step)
            return end, None if chance.random() < 0.5 else some_patterns(chance, there), ".", None
        spec = some_spec(chance, there)
        other = chance.choice(self.known)
        reading = {"other": Reading(other)} if chance.random() < 0.1 else {}
        self.story.append(f"open {base[:4]} with {spec}")
        view = await self.item.open(base, **spec, reading=reading)
        if reading:
            assert unpack(await view.packed("/reading/other"))[0] == self.item.trees[other], (
                "S6: /reading is not the commit"
            )
        for turn in call["turns"]:
            await self._turn(view, turn)
        return view.commit, None, ".", view

    async def _turn(self, view: View, turn: Step) -> None:
        self.count["turns"] += 1
        commands = []
        for seed in turn["acts"]:
            act, file = some_act(random.Random(seed), view.model.shown(), self.maker.own_system)
            commands.append(f"{act}\n")
            if file:
                view.writers[file] = f"{file} ".encode()
        self.story.append(f"turn at {view.commit[:4]}:\n{''.join(commands)}")
        half = len(commands) // 2
        if half:
            await view.do("".join(commands[:half]))
        await self._cut(view, turn["cut"])
        if commands:
            await view.do("".join(commands[half:]))
        mine = await view.end_turn()
        if turn["evidence"] is not None and view.model.evidence:
            await view.move(await self._evidence(view, mine, random.Random(turn["evidence"])))

    async def _cut(self, view: View, how: str | None) -> None:
        """W10: end the box in the middle of the turn. The files stay as they are."""
        if how == "too long":
            assert (await repeat(lambda: view.view.exec("sleep 60", timeout_s=0.2))).exit_code == 124
        elif how == "cancelled":
            await cut_off(view.view.exec("sleep 60"), after=0.1)
        if how:
            self.count["boxes cut off"] += 1
            assert await view.look() == await view.look(), "W10: a process outlived its box"

    async def _evidence(self, view: View, at: CommitId, chance: random.Random) -> CommitId:
        """What a check writes: with a command in a view of its own, or from this computer."""
        folder, covers = view.model.folder, chance.choice(view.model.evidence)
        names = [name for name in [*view.model.beside, *PARTS, "d/a", "c/a.md"] if model.covers(covers, name)]
        if not names:
            return at
        name = chance.choice(names)
        self.count["evidence"] += 1
        with suppress(model.Refused, model.Busy):
            self.story.append(f"evidence {name!r} on {at[:4]}")
            if chance.random() < 0.5:
                return await self.item.change(at, Write(name if folder == "." else f"{folder}/{name}", b"evidence"))
            check = await self.item.open(at, writes=covers, folder=folder)
            await check.do(f"mkdir -p {quoted(name.rpartition('/')[0] or '.')}; echo evidence > {quoted(name)}")
            end = await check.end_turn()
            await check.close()
            return await self.item.land(at, at, end, only=covers, folder=folder)
        return at

    async def _change(self, at: CommitId, chance: random.Random) -> CommitId:
        with tempfile.TemporaryDirectory(dir=self._local) as folder:
            there = self.item.trees[at]
            others = {commit: self.item.trees[commit] for commit in self.known}
            changes = [some_change(chance, there, others, Path(folder, str(n))) for n in range(chance.randint(1, 3))]
            self.story.append(f"change {at[:4]} with {changes}")
            try:
                return await self.item.change(at, *changes)
            except model.Refused:
                self.count["refused"] += 1
                return at

    async def _look(self, at: CommitId, chance: random.Random) -> None:
        """Old commits are as they were, and the ways to read them agree."""
        for commit in {at, *chance.choices(self.known, k=3)}:
            there = self.item.trees[commit]
            await self.item.check(commit)
            some = some_patterns(chance, there)
            await self.item.check_digest(commit, some)
            await self.item.check_digest(commit)
            covered = [name for name in sorted(there) if model.covers(some, name)]
            assert [file.name for file in await self.item.history.files(commit, some)] == covered, some
            name = some_name(chance, there)
            try:
                content = model.read(there, name)
            except model.Refused:
                try:
                    await self.item.history.read(commit, name)
                except FileProblem:
                    continue
                raise AssertionError(f"{name!r} was read, and is no file inside") from None
            assert await self.item.history.read(commit, name) == content
        await (await self.item.open(commit)).close()  # Which compares what is really there.
        folder = chance.choice([".", *sorted({folder for name in there for folder in model.around(name)})])
        with tempfile.TemporaryDirectory(dir=self._local) as to:
            await self.item.history.fetch(commit, some, Path(to), folder)
            assert look_at(Path(to)) == model.fetch(there, some, folder), (some, folder)


def _in_words(tree: Tree) -> str:
    """What a commit holds, but for how far a process got that wrote until its turn ended."""
    return repr(sorted((name, repr(what)) for name, what in tree.items() if not re.fullmatch(r"(.*/)?w\d+", name)))


@asynccontextmanager
async def together() -> AsyncIterator[Callable[[Any], None]]:
    """A `TaskGroup` that raises the first error as it is."""
    try:
        async with asyncio.TaskGroup() as group:
            yield lambda work: group.create_task(work)
    except BaseExceptionGroup as errors:
        first: BaseException = errors
        while isinstance(first, BaseExceptionGroup):
            first = first.exceptions[0]
        raise first from None


class Insistent:
    """A history that is asked for some operations more than once with the same ID, as after a lost connection (F6):
    at once, or again after the first was cut off."""

    def __init__(self, whole: History, count: Counter[str]) -> None:
        self.whole, self._count, self._chance = whole, count, random.Random(1)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.whole, name)

    async def ask(self, operation: Callable[[], Any]) -> Any:
        dice = self._chance.random()
        if dice < 0.1:
            self._count["asked twice at once"] += 1
            one, two = await asyncio.gather(operation(), operation())
            assert one == two, f"F6: {one} is not {two}"
            return one
        if dice < 0.2:
            self._count["asked again"] += 1
            cut_off = asyncio.create_task(operation())
            await asyncio.wait([cut_off], timeout=self._chance.random() * 0.05)
            cut_off.cancel()
            await asyncio.gather(cut_off, return_exceptions=True)
        return await operation()

    async def change(self, at: CommitId, changes: list[Change], id: CommitId) -> None:
        await self.ask(lambda: self.whole.change(at, changes, id))

    async def land(self, onto: CommitId, base: CommitId, end: CommitId, id: CommitId, **more: Any) -> Any:
        return await self.ask(lambda: self.whole.land(onto, base, end, id, **more))

    async def open(self, at: CommitId, spec: ViewSpec) -> InsistentView:
        return InsistentView(await self.whole.open(at, spec), self)


class InsistentView:
    def __init__(self, view: RealView, history: Insistent) -> None:
        self._view, self._history = view, history

    def __getattr__(self, name: str) -> Any:
        return getattr(self._view, name)

    async def commit(self, id: CommitId) -> Any:
        return await self._history.ask(lambda: self._view.commit(id))


# Runs, and making a failure smaller


async def work_at_random(maker: Maker, folder: Path, seed: int, seconds: float) -> Counter[str]:
    """Random steps for some time. After a failure, the error says how to repeat it."""
    until = time.monotonic() + seconds
    if repeated := os.environ.get("MINICOMB_REPEAT"):
        await run(maker, folder / "again", json.loads(Path(repeated).read_text()))
        return Counter()
    work = Work(maker, folder / "record")
    await work.begin()
    try:
        for number in itertools.count():
            if time.monotonic() > until:
                break
            await work.step(random_step(random.Random(f"{seed}/{number}")))
    except Exception as error:
        steps, again = await shrink(maker, folder, work.done, until=time.monotonic() + min(seconds, 60))
        file = Path(tempfile.mkdtemp()) / "steps.json"
        file.write_text(json.dumps(steps))
        story = "\n".join((again.story if again else work.story)[-20:])
        raise AssertionError(
            f"seed {seed} failed at step {len(work.done)}: {again or error}\nThese {len(steps)} steps "
            f"{'fail like this' if again else 'did not fail again, so the exact moment counts'}: {json.dumps(steps)}\n"
            f"{story}\nTo repeat them, run the test with MINICOMB_REPEAT={file}"
        ) from error
    await work.item.history.close()
    return work.count + Counter(commits=len(work.item.trees))


class Failure(Exception):
    """What went wrong, and all that was done before."""

    def __init__(self, error: Exception, story: list[str]) -> None:
        super().__init__(f"{type(error).__name__}: {error}")
        self.story = story


async def run(maker: Maker, record: Path, steps: list[Step]) -> None:
    """These steps on a new item."""
    work = Work(maker, record)
    await work.begin()
    try:
        for step in steps:
            await work.step(copy.deepcopy(step))
    except Exception as error:
        raise Failure(error, work.story) from error
    finally:
        with suppress(Exception):
            await asyncio.wait_for(work.item.history.close(), 30)


async def shrink(maker: Maker, folder: Path, steps: list[Step], until: float) -> tuple[list[Step], Failure | None]:
    """Leave out whatever can go while it still fails. Also gives the last failure, if there was one."""
    number = itertools.count()
    last: Failure | None = None

    async def fails(some: list[Step]) -> bool:
        nonlocal last
        try:
            await asyncio.wait_for(run(maker, folder / f"smaller-{next(number)}", some), 120)
        except Failure as error:
            last = error
            return True
        except TimeoutError:  # Too many steps to do them again.
            return False
        return False

    if not await fails(steps):
        return steps, None
    size = max(1, len(steps) // 2)
    while size and time.monotonic() < until:
        for start in range(len(steps) - size, -1, -size):
            fewer = steps[:start] + steps[start + size :]
            if time.monotonic() < until and await fails(fewer):
                steps = fewer
        size //= 2
    tried: set[str] = set()
    while time.monotonic() < until and (fewer := _next_smaller(steps, tried)) is not None:
        if await fails(fewer):
            steps = fewer
    return steps, last


def _next_smaller(steps: list[Step], tried: set[str]) -> list[Step] | None:
    """The steps without one call, turn, act or step that is inside of them, and that was not tried yet."""
    for smaller in _each_smaller(steps):
        text = json.dumps(smaller)
        if text not in tried:
            tried.add(text)
            return smaller
    return None


def _each_smaller(value: Any) -> Iterator[Any]:
    """The same data without one element of one of its lists."""
    if isinstance(value, list):
        for index, each in enumerate(value):
            if len(value) > 1 or not isinstance(each, dict):
                yield value[:index] + value[index + 1 :]
            for smaller in _each_smaller(each):
                yield [*value[:index], smaller, *value[index + 1 :]]
    elif isinstance(value, dict):
        for key, each in value.items():
            for smaller in _each_smaller(each):
                yield {**value, key: smaller}
