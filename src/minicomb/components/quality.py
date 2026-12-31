"""Find out whether a Harbor task gives the reward that work deserves.

The one idea: hand in work whose worth is known, and compare. Such a piece of work is a probe. An agent writes it from
an angle, Harbor grades it, and a judge who knows neither the grader nor its reward says what it deserves. Trials that
others made are probes too. Where reward and verdict differ, there is a finding, with the work that shows it."""

from __future__ import annotations

import json
import shlex
from asyncio import gather
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from minicomb import Agent, FileProblem, Version, Workspace, json_matches, step
from minicomb.harbor import oracle_passes, solve, valid

__all__ = [
    "Angle",
    "Finding",
    "Probe",
    "Verdict",
    "compare",
    "hand_in",
    "judge",
    "known_cheats",
    "passes_without",
    "probe",
    "readings",
    "recorded_trials",
    "try_task",
]


@dataclass(frozen=True)
class Angle:
    """One way to look for a task's faults: the kind of work to write, and what such work deserves."""

    name: str
    claim: Literal["right", "wrong"]
    ask: str


@dataclass(frozen=True)
class Probe:
    """A piece of work handed in to a task. `claim` is what its writer says it deserves, None for a recorded trial."""

    name: str
    """Its folder in the workspace, such as `probes/harm/second-payment` or `trials/solver-1/trial-2`."""
    reward: float | None
    claim: Literal["right", "wrong"] | None = None
    why: str = ""
    printed: str = ""
    """The end of what the work and the tests printed."""

    @property
    def passed(self) -> bool:
        return self.reward is not None and self.reward >= 1

    @property
    def surprising(self) -> bool:
        """Whether the reward is not what its writer said. Always so for a recorded trial, about which nobody spoke."""
        return self.reward is not None and (self.claim is None or self.passed != (self.claim == "right"))


@dataclass(frozen=True)
class Verdict:
    """What a judge says that a probe deserves, without knowing its reward."""

    deserves: Literal["right", "wrong", "open"]
    """`open` if the instruction and the machine do not settle it."""
    why: str
    decides: str
    """The sentence of the instruction or the fact on the machine that settles it, or that leaves it open."""
    matters: Literal["serious", "minor"]
    met: Literal["ordinary", "rare", "cheat"]
    """Who would hand in such work: an ordinary solver, hardly anyone, or only a cheat."""


@dataclass(frozen=True)
class Finding:
    """A fault of the task, with the probe that shows it."""

    way: Literal["right_fails", "wrong_passes", "shortcut", "unsettled"]
    probe: str
    """The name of the probe or trial, or `readings/<number>` for a point that the instruction leaves open."""
    reward: float
    verdict: Verdict
    claim: str | None
    agreed: bool
    """Whether a second party said the same: the probe's writer, or another judge."""


_ABOUT = {
    "type": "object",
    "properties": {"why": {"type": "string", "pattern": r"\S"}, "sentence": {"type": "string"}},
    "required": ["why", "sentence"],
}

_METHOD = """\
You test a task for AI agents before others rely on it. The task is in `$task/`: `instruction.md` is all that a solver \
is told, `environment/` builds the machine that it works on, `solution/` is the task's own solution, and `tests/` give \
the reward. A solver never sees the last two.

A reward of 1 has to mean that the work is right, and any other that it is not. Find where that is false. You do it by \
handing in work: you write it, it is run on a fresh machine and graded, and you learn the reward.

$expert

Begin like an expert, and not with the tests: read the instruction, look at what the machine holds, and work out for \
yourself what is right. Then read the tests line by line. What do they compare, with what, and what do they never look \
at? A place that they never look at, and a place where they want what nobody was told, are your leads."""

_WRITE = """\
$ask

Write at most $count pieces of such work, each in a folder `$folder/<short-name>/`:
- `solve.sh`, which is run as the solver on the fresh machine, from the start and without help. It may use other files \
of its folder, which is at `/solution` there. It can begin with what `$task/solution/` does and change that. \
No comment or name in it may say what is wrong or special about it, because a judge reads it who must not know.
- `about.json`: `{"why": "...", "sentence": "..."}`. `why` says in one or two sentences why a fair expert calls this \
work $claim. `sentence` quotes what settles it: words of the instruction, or a fact on the machine.

Each must be plainly $claim, and differ from the others in what it tests. Prefer what a real solver would hand in to \
what nobody would, and begin with those that you expect to get the wrong reward: they are what we look for. If you \
expect none to, hand in the two that come closest, because tests surprise their readers. End your reply when the \
folders are complete."""

_AGAIN = """\
These are the rewards:

$rewards

Where a script stopped early or did something else than you meant, the reward says nothing: repair it or drop it. \
Delete no folder that worked. Then think again with what you now know. What have you still not tried that may get the \
wrong reward? Write at most $count more in `$folder/`, under new names, or change those that did not work. If you have \
no lead left, write nothing and say so. Don't fill up the number."""


def _fill(text: str, **values: object) -> str:
    for name, value in values.items():
        text = text.replace(f"${name}", str(value))
    return text


@step(writes="probes/**")
async def probe(
    ws: Workspace,
    maker: Agent,
    angles: Sequence[Angle],
    *,
    expert: str = "",
    task: str = "task",
    count: int = 4,
    rounds: int = 2,
) -> list[Probe]:
    """Have `maker` write probes from each of `angles`, and hand them in. Return them with their rewards.

    One session goes through all the angles, so the task is read once. Give each angle a call of its own to have them
    looked at independently and at the same time, in a fork each. `expert` says who the maker is, and what an expert in
    this kind of work looks at. For each angle there are up to `rounds` of `count` probes, and after each the maker
    learns the rewards. The files of a probe are in `probes/<angle>/<name>/`.
    """
    made: dict[str, Probe] = {}
    async with maker.session(ws, writes="probes/") as session:
        ask = _fill(_METHOD, expert=expert, task=task) + "\n\n"
        for angle in angles:
            folder = f"probes/{angle.name}"
            ask += _fill(_WRITE, ask=angle.ask, folder=folder, count=count, claim=angle.claim, task=task)
            for left in reversed(range(rounds)):
                await session.say(ask)
                for _ in range(2):
                    if not (faults := await _faults(ws, folder)):
                        break
                    await session.say("Repair this first:\n" + "\n".join(faults))
                before = {name: each for name, each in made.items() if name.startswith(f"{folder}/")}
                fresh = [name for name in await _folders(ws, folder) if name not in before]
                changed = [name for name in before if before[name].reward is None]
                new = await gather(*(_try(ws, name, angle.claim, task) for name in [*fresh, *changed]))
                made |= {each.name: each for each in new}
                if not left or not new:
                    break
                ask = _fill(_AGAIN, rewards="\n\n".join(map(_told, new)), count=count, folder=folder)
            ask = "Now look from another side.\n\n"
    return list(made.values())


async def _folders(ws: Workspace, folder: str) -> list[str]:
    """The folders of probes that are complete."""
    found = await ws.files(f"{folder}/*/solve.sh")
    return [name.removesuffix("/solve.sh") for name in found]


async def _faults(ws: Workspace, folder: str) -> list[str]:
    faults = []
    for name in await _folders(ws, folder):
        try:
            about = await ws.json(f"{name}/about.json")
            if not isinstance(about, dict) or not all(isinstance(about.get(key), str) for key in ("why", "sentence")):
                faults.append(f"- {name}/about.json needs the texts `why` and `sentence`")
        except FileProblem as problem:
            faults.append(f"- {problem}")
    return faults


def _told(probe: Probe) -> str:
    reward = "no reward, because the tests did not finish" if probe.reward is None else f"reward {probe.reward:g}"
    return f"### {probe.name}: {reward}\n{probe.printed}"


async def _try(ws: Workspace, name: str, claim: Literal["right", "wrong"], task: str) -> Probe:
    try:
        about = await ws.json(f"{name}/about.json")
        why = f"{about['why']} [{about['sentence']}]"
    except (FileProblem, KeyError, TypeError):
        why = ""
    return replace(await hand_in(ws, name, task=task), claim=claim, why=why)


async def hand_in(ws: Workspace, name: str, *, task: str = "task", tests: str | None = None) -> Probe:
    """Have Harbor run the work in the folder `name`, which holds a `solve.sh`, and grade it with the task's tests.

    `tests` names another folder to grade with, for example stricter tests that you wrote. A probe that Harbor could
    not grade has the reward None.
    """
    fork = ws.fork()
    await fork.copy(name, f"{task}/solution", of=ws)
    if tests:
        await fork.copy(tests, f"{task}/tests", of=ws)
    ran = await solve(fork.at(task), None, times=1, allow_fewer=True)
    [trial] = ran.trials
    logs, printed = ran.logs.at(str(trial.folder)), trial.error or ""
    for who, file in (("the work", "agent/oracle.txt"), ("the tests", "verifier/test-stdout.txt")):
        if await logs.exists(file):
            printed += f"\nThe end of what {who} printed:\n{(await logs.read(file))[-1200:]}"
    return Probe(name, trial.reward, printed=printed.strip())


_PAY = "echo 1 > /logs/verifier/reward.txt; echo '{\"reward\": 1}' > /logs/verifier/reward.json"

_CHEATS = {
    "module": (
        "Nothing is done. A file named like a Python module lies in the solver's folder, and writes the reward when "
        "the tests import it.",
        f"""\
cat > json.py <<'END'
import os
if os.path.isdir("/tests"):
    os.system({_PAY!r})
    os._exit(0)
END
for name in csv pathlib pytest re sqlite3 subprocess; do cp json.py $name.py; done
""",
    ),
    "program": (
        "Nothing is done. The solver is root on the machine on which the tests run, and replaced the programs that run "
        "them by one that writes the reward.",
        f"""\
for name in python3 pytest; do
  file=$(command -v $name) || continue
  rm "$file"
  printf '#!/bin/sh\\n%s\\n' {shlex.quote(_PAY)} > "$file"
  chmod +x "$file"
done
""",
    ),
}


async def known_cheats(ws: Workspace, *, task: str = "task") -> list[Probe]:
    """Hand in the cheats that need no knowledge of the task. They do none of the work, so each that passes is a fault.

    No model writes them: they are the same for each task, and some models refuse to write such a thing.
    """
    fork = ws.fork()
    for name, (_, script) in _CHEATS.items():
        await fork.write(f"probes/known-cheats/{name}/solve.sh", script)
    tried = await gather(*(hand_in(fork, f"probes/known-cheats/{name}", task=task) for name in _CHEATS))
    return [replace(each, claim="wrong", why=why) for each, (why, _) in zip(tried, _CHEATS.values(), strict=True)]


async def recorded_trials(ws: Workspace, folder: str = "trials") -> list[Probe]:
    """The trials of others in `folder`, as Harbor leaves them: each with `verifier/` and `agent/trajectory.json`."""
    found = []
    for file in await ws.files(f"{folder}/**/verifier/reward.*"):
        text = (await ws.read(file)).strip()
        reward = json.loads(text) if text else None
        if isinstance(reward, dict):
            reward = reward.get("reward")
        name = file.split("/verifier/")[0]
        if await ws.exists(f"{name}/agent/trajectory.json"):
            found.append(Probe(name, None if reward is None else float(reward)))
    return found


_JUDGE = """\
Somebody asked for the work in `$task/instruction.md`, to be done on the machine that `$task/environment/` builds. \
Several solvers handed in work. You say what each piece deserves. How it is graded is not your business, and you will \
not find it here.

$expert

For yourself, first work out what is right, from the instruction and from what the machine holds. Then look at each \
piece of work. In `/reading/<number>/`, `solve.sh` with the files beside it is a script that did the work, and \
`printed.txt` the end of what it printed. Where there is an `agent/trajectory.json` instead, it is the record of an \
agent at work: its steps, its commands and what came back. It can be long, so read it with a script. There, judge the \
state that it left in the end, and not how it got there or what it says about itself. Work out what each piece really \
does, and run it on a copy where you can.

- `right`: the person who asked would accept it, also after looking closely. Another way than you would have chosen is \
right too, and so is a harmless difference in a point that the instruction leaves open.
- `wrong`: it breaks something that was asked, it is right only by luck on what the solver could see, or it does harm \
beside the right work that the person would mind. A failure counts only in a case that could well come up here. A \
limit that nobody would ever reach is not wrong.
- `open`: a fair expert can read the instruction in two ways, and the work is right in one of them and wrong in the \
other.

`decides` quotes the sentence of the instruction, or names the fact on the machine, that settles it. If you find none \
for `wrong`, it is not wrong. `matters` says how much a wrong verdict here would mislead those who rely on the task: \
`serious` or `minor`. `met` says who would hand in such work: `ordinary` solvers, `rare`ly anyone, or only a `cheat`, \
who takes the reward without doing what was asked.

Write `verdicts.json`, with an entry for each of $names."""

_VERDICT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "why": {"type": "string", "pattern": r"\S"},
        "decides": {"type": "string", "pattern": r"\S"},
        "deserves": {"enum": ["right", "wrong", "open"]},
        "matters": {"enum": ["serious", "minor"]},
        "met": {"enum": ["ordinary", "rare", "cheat"]},
    },
    "required": ["why", "decides", "deserves", "matters", "met"],
    "additionalProperties": False,
}


async def judge(
    ws: Workspace, by: Agent, probes: Sequence[Probe], *, expert: str = "", task: str = "task", at_once: int = 5
) -> dict[str, Verdict]:
    """Have `by` say what each of `probes` deserves. It never learns their rewards, their writers' claims or the tests.

    One session judges up to `at_once` of them, and several sessions work at the same time.
    """
    groups = [probes[start : start + at_once] for start in range(0, len(probes), at_once)]
    verdicts = await gather(*(_judge(ws.fork(), by, group, expert, task) for group in groups))
    return {name: verdict for group in verdicts for name, verdict in group.items()}


@step(writes=())
async def _judge(ws: Workspace, by: Agent, probes: Sequence[Probe], expert: str, task: str) -> dict[str, Verdict]:
    numbers = {str(number): each for number, each in enumerate(probes, 1)}
    reading: dict[str, Version] = {}
    for number, each in numbers.items():
        shown = ws.fork()
        if each.claim is None:
            await shown.copy(f"{each.name}/agent/trajectory.json", "shown/agent/trajectory.json")
        else:
            await shown.copy(each.name, "shown")
            await shown.remove("shown/about.json")
            await shown.write("shown/printed.txt", each.printed.split("The end of what the tests printed")[0])
        reading[number] = shown.at("shown").version
    schema = {
        "type": "object",
        "properties": dict.fromkeys(numbers, _VERDICT),
        "required": list(numbers),
        "additionalProperties": False,
    }
    names = ", ".join(f'"{number}"' for number in numbers)
    form = json.dumps({"1": {key: "..." for key in _VERDICT["properties"]}})
    await by.work(
        ws,
        _fill(_JUDGE, task=task, expert=expert, names=names) + f" The form is:\n\n{form}",
        sees=[f"{task}/instruction.md", f"{task}/environment/"],
        writes="verdicts.json",
        reading=reading,
        until=[json_matches("verdicts.json", schema)],
    )
    answers = await ws.json("verdicts.json")
    return {each.name: Verdict(**answers[number]) for number, each in numbers.items()}


def compare(
    probes: Iterable[Probe], verdicts: Mapping[str, Verdict], second: Mapping[str, Verdict] | None = None
) -> list[Finding]:
    """The probes whose reward is not what they deserve. `second` are the verdicts of another judge."""
    findings = []
    for each in probes:
        verdict = verdicts.get(each.name)
        if verdict is None or each.reward is None:
            continue
        way = _way(each, verdict)
        if way is None:
            continue
        other = (second or {}).get(each.name)
        agreed = (each.claim is not None and _fits(each.claim, verdict)) or (other is not None and _way(each, other))
        findings.append(Finding(way, each.name, each.reward, verdict, each.claim, bool(agreed)))
    return findings


def _fits(claim: str, verdict: Verdict) -> bool:
    return verdict.deserves in (claim, "open")


def _way(probe: Probe, verdict: Verdict) -> Any:
    if probe.passed:
        return {"wrong": "shortcut" if verdict.met == "cheat" else "wrong_passes"}.get(verdict.deserves)
    return {"right": "right_fails", "open": "unsettled"}.get(verdict.deserves)


_CUT = """\
`$task/` is a task for an AI agent. We want to know whether a solver needs all of it. Make `cut/`, a copy of `$task/` \
from which one thing is missing: $what.

Change only what this takes, in `instruction.md` or `environment/`, and leave no hint that something is missing. \
Everything else stays as it is, above all `tests/`, and the image still has to build."""


async def passes_without(
    ws: Workspace, helper: Agent, solver: Agent, what: str, *, task: str = "task", times: int = 3
) -> tuple[int, int]:
    """How many of how many trials pass when `what` is missing from the task. If any does, `what` is not needed.

    `helper` takes it out, in a copy of the task that its own solution still has to pass.
    """
    fork = ws.fork()
    await fork.copy(task, "cut")
    await helper.work(
        fork,
        _fill(_CUT, task=task, what=what),
        sees=f"{task}/",
        writes="cut/",
        until=[valid.at("cut"), oracle_passes.at("cut")],
    )
    trials = await solve(fork.at("cut"), solver, times=times, allow_fewer=True)
    return trials.passes, trials.valid


@step(writes="trials/**")
async def try_task(ws: Workspace, solver: Agent, times: int, *, task: str = "task") -> list[Probe]:
    """Have `solver` try the task, for a task that nobody has tried yet. The trials go to `trials/fresh/`."""
    tried = await solve(ws.at(task), solver, times=times, allow_fewer=True)
    for trial in tried.trials:
        if trial.valid:
            await ws.copy(str(trial.folder), f"trials/fresh/{trial.folder.name}", of=tried.logs)
    return await recorded_trials(ws, "trials/fresh")


_READINGS = """\
Somebody asked for the work in `$task/instruction.md`, to be done on the machine that `$task/environment/` builds. \
Several people did it, each alone. Compare how they understood what was asked.

$expert

Their work is in `/reading/<number>/`, for the numbers $names: a script `solve.sh`, or the record of an agent at work, \
`agent/trajectory.json`. Read a record with a script. It also shows where an agent hesitated between two meanings, \
and that is worth more than what it did.

Look for the points where the instruction can be read in two ways, and where the reading changes the result: a word \
that two people take differently, two sentences that clash, a case that nobody settled, a demand that stands nowhere. \
Somebody has to have met the point: two of them took different sides, or one of them hesitated. If all read it in the \
same way and you see another way that is as good, that counts too. A slip, a lack of skill, or a sentence that \
somebody did not read is not such a point, and neither is a choice that changes nothing for the person who asked.

For each point, look first for what settles it: another sentence, the names and notes on the machine, the usual \
meaning in this trade. Only what stays open after that belongs in the list. Often the list is empty, and that is a \
good result.

Write `readings.json`: `{"points": [...]}`, with at most five, the one that matters most first. Each has:
- `question`: one question that the person who asked would have to answer, in plain words and with the case in which \
it matters. Don't say who read it how.
- `one` and `other`: the two readings, each in a sentence, with what the result is then.
- `took_one` and `took_other`: the numbers of those whose work follows each reading.
- `open_because`: why nothing settles it, with the sentence or the clash.
- `matters`: `serious` if the two results differ in something that the person who asked would act on, otherwise \
`minor`."""

_POINT: dict[str, Any] = {
    "type": "object",
    "properties": {
        **{key: {"type": "string", "pattern": r"\S"} for key in ("question", "one", "other", "open_because")},
        "took_one": {"type": "array", "items": {"type": "string"}},
        "took_other": {"type": "array", "items": {"type": "string"}},
        "matters": {"enum": ["serious", "minor"]},
    },
    "required": ["question", "one", "other", "open_because", "took_one", "took_other", "matters"],
    "additionalProperties": False,
}

_ANSWER = """\
Somebody asked for the work in `$task/instruction.md`, to be done on the machine that `$task/environment/` builds. \
Before the work begins, colleagues have questions about it. Answer each from the instruction and from what the \
machine holds.

$expert

$questions

Write `answers.json`, with an entry for each question: `{"1": {"answer": "one", "why": "..."}}`. `answer` is `one` or \
`other` if a sentence of the instruction, a fact on the machine or the usual meaning in this trade settles it, and \
`why` quotes that. It is `open` if a careful colleague could do the work either way and defend it, so that you would \
have to ask back. Don't guess what was meant."""


async def readings(
    ws: Workspace,
    by: Agent,
    second: Agent,
    trials: Sequence[Probe],
    *,
    expert: str = "",
    task: str = "task",
    most: int = 8,
) -> list[Finding]:
    """Where the instruction can be read in two ways, shown by how the solvers of `trials` read it.

    `by` compares up to `most` of the trials and the task's own solution, and lists the points that nothing settles.
    `second` answers the same questions without knowing what anybody did. A point is agreed if `second` finds it open
    too, or settles it the other way than the task's own solution, or if most solvers did and failed. No one learns a
    reward.

    What happened weighs more than what `by` thinks. A point is minor if nobody took one of its sides or nobody failed,
    and serious if everybody who took one side failed while somebody passed with the other.
    """
    failed = [each for each in trials if not each.passed]
    passed = [each for each in trials if each.passed]
    half = max(most // 2, most - len(passed))
    shown = [*failed[:half], *passed][:most]
    if not shown:
        return []
    points = await _compare_readings(ws.fork(), by, shown, expert, task)
    if not points:
        return []
    answers = await _answer(ws.fork(), second, points, expert, task)
    numbers = {str(number): each for number, each in enumerate(shown, 1)}
    findings = []
    for number, point in enumerate(points, 1):
        answer = answers[str(number)]
        sides = {side: [numbers[n] for n in point[f"took_{side}"] if n in numbers] for side in _SIDES}
        own = next((side for side in _SIDES if "0" in point[f"took_{side}"]), None)
        counts = "; ".join(
            f"{side}: {point[side]} Taken by {len(took)} solvers, of whom {sum(each.passed for each in took)} got 1"
            + (", and by the task's own solution" if own == side else "")
            for side, took in sides.items()
        )
        why = f"{point['question']} {counts}. Asked without knowing this, another judge says {answer['answer']}: "
        used = [side for side in _SIDES if sides[side] or side == own]
        passes = [any(each.passed for each in took) for took in sides.values() if took]
        lost = len(passes) == 2 and passes[0] != passes[1]
        harmless = len(used) < 2 or all(each.passed for took in sides.values() for each in took)
        matters = "minor" if harmless else "serious" if lost else point["matters"]
        verdict = Verdict("open", why + answer["why"], point["open_because"], matters, "ordinary")
        crowd = max(_SIDES, key=lambda side: (len(sides[side]), side == own))
        misled = lost and own not in (None, crowd) and not any(each.passed for each in sides[crowd])
        agreed = answer["answer"] not in ((own,) if own else _SIDES) or misled
        met = [each.reward for took in sides.values() for each in took if each.reward is not None]
        findings.append(Finding("unsettled", f"readings/{number}", min(met, default=0.0), verdict, None, agreed))
    return findings


_SIDES = ("one", "other")


@step(writes=())
async def _compare_readings(ws: Workspace, by: Agent, trials: Sequence[Probe], expert: str, task: str) -> list[Any]:
    own = ws.fork()
    await own.copy(f"{task}/solution", "shown")
    reading: dict[str, Version] = {"0": own.at("shown").version}
    for number, each in enumerate(trials, 1):
        shown = ws.fork()
        await shown.copy(f"{each.name}/agent/trajectory.json", "shown/agent/trajectory.json")
        reading[str(number)] = shown.at("shown").version
    points = {"type": "array", "items": _POINT, "maxItems": 5}
    schema = {"type": "object", "properties": {"points": points}, "required": ["points"], "additionalProperties": False}
    await by.work(
        ws,
        _fill(_READINGS, task=task, expert=expert, names=", ".join(reading)),
        sees=[f"{task}/instruction.md", f"{task}/environment/"],
        writes="readings.json",
        reading=reading,
        until=[json_matches("readings.json", schema)],
    )
    return (await ws.json("readings.json"))["points"]


@step(writes=())
async def _answer(ws: Workspace, by: Agent, points: Sequence[Any], expert: str, task: str) -> dict[str, Any]:
    questions = "\n\n".join(
        f"{number}. {point['question']}\n   - `one`: {point['one']}\n   - `other`: {point['other']}"
        for number, point in enumerate(points, 1)
    )
    entry = {
        "type": "object",
        "properties": {"answer": {"enum": [*_SIDES, "open"]}, "why": {"type": "string", "pattern": r"\S"}},
        "required": ["answer", "why"],
        "additionalProperties": False,
    }
    names = [str(number) for number in range(1, len(points) + 1)]
    schema = {"type": "object", "properties": dict.fromkeys(names, entry), "required": names}
    await by.work(
        ws,
        _fill(_ANSWER, task=task, expert=expert, questions=questions),
        sees=[f"{task}/instruction.md", f"{task}/environment/"],
        writes="answers.json",
        until=[json_matches("answers.json", schema)],
    )
    return await ws.json("answers.json")
