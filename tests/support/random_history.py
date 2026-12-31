"""Random work on one item, done in a real history and in the model at once.

It finds what depends on the exact moment, which no row of a table reaches. The same seed takes the same steps, as long
as everything answers in the same order.
"""

from __future__ import annotations

import asyncio
import itertools
import random
import re
import shlex
import tempfile
import time
from collections import Counter
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from minicomb import patterns
from minicomb.engine.files.history import Bring, Change, Copy, Reading, Remove, ViewSpec, Write
from minicomb.engine.files.history import View as RealView
from minicomb.engine.files.home import History
from minicomb.engine.files.trees import CommitId
from minicomb.errors import FileProblem
from tests.support import model
from tests.support.model import File, Link, Patterns, Tree
from tests.support.twice import KEY, LEFT, Item, Maker, View, cut_off, lay_out, left_running, look_at, repeat, unpack

type Step = dict[str, Any]
"""One step. `random_step` says which there are."""

PARTS = ["a", "b", "c", "d", "a.md", "b.md"]
ODD_PARTS = ["x y", "\udcff", "é\n", "[a]", "-r", "$HOME", ".hidden", "a'b\"", "\U0001f41d", f"k{KEY}"]


# What to do


def random_step(chance: random.Random, depth: int = 0) -> Step:
    """A `line` has steps of its own and lands, a `view` has replies and lands, and those of one step run at once."""
    kind = chance.choices(["calls", "change", "look", "back"], [6, 1.5, 1.5, 0 if depth else 1])[0]
    step: Step = {"do": kind, "seed": _seed(chance)}
    if kind == "calls":
        count = chance.choice([1, 2, 2, 3, 4] if depth == 0 else [1, 2])
        step["calls"] = [_random_call(chance, depth) for _ in range(count)]
        if depth == 0:
            step["crash"] = [round(chance.random(), 2) for _ in range(chance.choice([0, 0, 0, 1, 3]))]
            step["lose"] = round(chance.random() * 2, 2) if chance.random() < 0.1 else None
    return step


def _random_call(chance: random.Random, depth: int) -> Step:
    call: Step = {"seed": _seed(chance), "lands": chance.random() < 0.8}
    if depth < 2 and chance.random() < 0.25:
        call["steps"] = [random_step(chance, depth + 1) for _ in range(chance.randint(1, 3))]
        return call
    replies = chance.choice([1, 1, 2, 3])
    call["replies"] = [
        {
            "acts": [_seed(chance) for _ in range(chance.choice([0, 1, 3, 6, 10]))],
            "cut": chance.choice(["too long", "cancelled"]) if chance.random() < 0.15 else None,
            "then": _seed(chance),
        }
        for _ in range(replies)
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
        links = [model.as_bytes(what.to) for what in there.values() if isinstance(what, Link)]
        return Write(name, chance.choice([b"", b"%d" % _seed(chance), f"{KEY}!".encode(), *links[:2]]))
    if kind == "remove":
        return Remove(some_patterns(chance, there, 2))
    if kind == "bring":
        lay_out({"a": File(b"%d" % _seed(chance)), "d/b": File(b"x", True), "d/l": Link("../a")}, folder / "x")
        return Bring(folder / "x" / chance.choice([".", "a", "d", "d/l"]), name)
    of = chance.choice(list(others)) if kind == "copy from" else None
    return Copy(some_name(chance, others[of] if of else there), chance.choice([name, name, name, "."]), of)


def some_act(chance: random.Random, there: Tree) -> tuple[str, str | None]:
    """One thing that an agent does, in bash. The second value is the file that a process then goes on writing."""
    name, other = some_name(chance, there), some_name(chance, there)
    one, two, text = quoted(name), quoted(other), f"{_seed(chance)}"
    room = f"mkdir -p {quoted(name.rpartition('/')[0] or '.')}"
    # Links that lead away lead to what nobody has, because without a system of its own a view could reach it.
    targets = [other, f"../{other}", f"../../{other}", name.rpartition("/")[2], "/nowhere/x", "none/none"]
    # Nothing can be written through the last one.
    targets += [f"{KEY}/x", "/workspace/a", "/tmp", "..", "."]
    target = quoted(chance.choice(targets), "")
    link = quoted(chance.choice([what.to for what in there.values() if isinstance(what, Link)] or targets), "")
    write = f"[ -p {one} ] || echo {text}"  # To write into a pipe would wait for a reader.
    acts = [
        f"{room}; {write} > {one}",
        f"{room}; {write} > {one}",
        f"{room}; [ -p {one} ] || printf %s {link} > {one}",  # A link and a file with the same text are not equal.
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
        # Only root can still look into a folder after this. In a real sandbox commands are root, here maybe not.
        f"[ $UID != 0 ] && [ -d {one} ] || chmod {chance.choice(['+x', '-x', '600', '755', '444'])} {one}",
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
        self.known = sorted(self.item.trees, key=lambda commit: _in_words(self.item.trees[commit]))
        crashing = asyncio.create_task(self._crash(step.get("crash") or []))
        working = asyncio.create_task(self._step(self.main, step))
        try:
            if step.get("lose") is not None:
                await asyncio.wait([working], timeout=step["lose"])
                if not working.done():
                    return await self._lose(working)
            self.main = await working
        finally:
            for task in (working, crashing):
                task.cancel()
            await asyncio.gather(working, crashing, return_exceptions=True)

    async def _crash(self, delays: list[float]) -> None:
        for delay in delays:
            await asyncio.sleep(delay)
            await self.maker.crash(self.item.history.whole)
            self.count["helpers killed"] += 1

    async def _lose(self, working: asyncio.Task[CommitId]) -> None:
        """F1 to F4: a new machine has all that the last save held, and whatever else it has is whole."""
        save_began = await self.maker.lose(self.item.history.whole)
        await asyncio.wait([working], timeout=0.2)
        assert not working.done() or not working.exception(), f"F4: {working}"
        await self.item.history.close()
        working.cancel()
        await asyncio.gather(working, return_exceptions=True)
        self.item.history = await self._make()
        assert await self.item.begin(self.first) in self.item.trees
        made, seen = list(self.item.trees), self.item.seen
        here = {commit for commit, there in zip(made, await self.item.history.has(made), strict=True) if there}
        safe = {commit for commit in made if seen.get(commit, save_began) < save_began}
        assert not safe - here, "the last save held a commit that is gone"
        for commit in made:
            if commit not in here:
                del self.item.trees[commit]
        for commit in list(self.item.trees)[-20:]:
            await self.item.check(commit)
        self.main = next(reversed(self.item.trees))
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
        replies = [asyncio.Event() for _ in range(len(calls) + 1)]
        replies[0].set()
        onto = base

        async def one(call: Step, place: int) -> None:
            nonlocal onto
            end, only, folder, view = await self._call(base, call)
            await replies[place].wait()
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
            replies[place + 1].set()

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
        for reply in call["replies"]:
            await self._reply(view, reply)
        return view.commit, None, ".", view

    async def _reply(self, view: View, reply: Step) -> None:
        self.count["replies"] += 1
        commands = []
        for seed in reply["acts"]:
            act, file = some_act(random.Random(seed), view.model.shown())
            commands.append(f"{act}\n")
            if file:
                view.writers[file] = f"{file} ".encode()
        self.story.append(f"reply at {view.commit[:4]}:\n{''.join(commands)}")
        half = len(commands) // 2
        if half:
            await view.do("".join(commands[:half]))
        await self._cut(view, reply["cut"])
        if commands:
            await view.do("".join(commands[half:]))
        mine = await view.end_reply()
        chance = random.Random(reply["then"])
        to = await self._evidence(view, mine, chance) if view.model.evidence and chance.random() < 0.5 else mine
        ways = chance.choices(self.known, k=chance.choice([0, 0, 0, 3]))
        folder = {*model.around(view.model.folder), view.model.folder}
        for commit in ways:
            if not folder & self.item.trees[commit].keys():
                await view.move(commit, is_quiet=True)
        if ways or to != mine:
            await view.move(to, is_quiet=chance.random() < 0.3)

    async def _cut(self, view: View, how: str | None) -> None:
        """W10: end the box in the middle of the reply. The files stay as they are."""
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
            end = await check.end_reply()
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
    """What a commit holds, but for how far a process got that wrote until its reply ended."""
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


async def work_at_random(maker: Maker, folder: Path, seed: int, seconds: float) -> Counter[str]:
    """Random steps for some time. After a failure, the error names the seed and tells what was done last."""
    work = Work(maker, folder / "record")
    await work.begin()
    await (await work.item.open(work.main)).close()
    until = time.monotonic() + seconds  # The start of the machine, for that first view, does not count.
    for number in itertools.count():
        if number and time.monotonic() > until:
            break
        try:
            await work.step(random_step(random.Random(f"{seed}/{number}")))
        except Exception as error:
            story = "\n".join(work.story[-20:])
            raise AssertionError(f"seed {seed} failed at step {number}: {error!r}\n{story}") from error
    await work.item.history.close()
    return work.count + Counter(commits=len(work.item.trees))
