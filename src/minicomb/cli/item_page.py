"""The page of an item: what happened in each of its steps, and what stopped it. And the page of one attempt, with what
the checks found and what each agent did."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from rich.text import Text

from minicomb.cli.run_page import at_work, cut_off_at, quiet_for, starts_a_sandbox
from minicomb.cli.text import (
    ENDLESS,
    MARKS,
    WRITING,
    clean,
    cost,
    costs,
    cut,
    duration,
    first_lines,
    flow,
    in_columns,
    inner_step,
    is_json,
    listed,
    many,
    pad,
    paragraphs,
    points_of,
    reason_of,
    those_that_stop,
    without_setting_up,
)
from minicomb.engine.events import ItemState
from minicomb.engine.parts import ItemVersion, Part, Reply
from minicomb.engine.shortfall import Shortfall
from minicomb.protocols import WORKSPACE

type Facts = Sequence[tuple[str, str | Text]]
type _Row = Part | ItemVersion
"""An attempt or something else that happened, or a version that was made outside all of these."""

_LINES = 3
"""How many lines of a problem the page of an item shows. That of the attempt has all of them."""


def item_page(
    item: ItemState,
    parts: Sequence[Part],
    now: float,
    width: int,
    *,
    versions: Sequence[ItemVersion] = (),
    facts: Facts = (),
) -> list[Text]:
    """What is known of an item, and what happened to it, step after step."""
    found = {problem for part in parts for problem in part.problems}
    if (reason := reason_of(item)) and not (item.problems and found.issuperset(item.problems)):
        facts = [("reason", "\n".join(paragraphs(reason, width - 12))), *facts]
    told = [Text(), *fact_lines(facts, width)] if facts else []
    return [*_head(item, now, width), *told, *_timeline(parts, versions, now, width)]


def live_item_page(item: ItemState, parts: Sequence[Part], now: float, width: int, height: int) -> list[Text]:
    """The page while the item runs: what happened to it, and as much of what its agents did last as fits below."""
    page, rows = _head(item, now, width), _timeline(parts, (), now, width)
    room = max((height - len(page)) // 2, 3)
    page += rows if len(rows) <= room else [Text("  …", "dim"), *rows[1 - room :]]
    for reply in [reply for part in parts for reply in part.replies if part.ended_at is None][-1:]:
        above = [Text(), *_who(reply, now, width)]
        page += [*above, *_did(reply, now, width, last=max(height - len(page) - len(above), 1))]
    return [cut(line, width) for line in page][:height]


def _head(item: ItemState, now: float, width: int) -> list[Text]:
    mark, style = MARKS[item.status]
    parts = [Text.assemble((mark, style), " ", (clean(item.id), "bold")), Text(item.status, style)]
    parts += [Text(duration(item.seconds(now))), Text(cost(item))]
    if item.machines_lost:
        parts.append(Text(f"{many(item.machines_lost, 'machine')} lost", "yellow"))
    head = flow(parts, width)
    if item.status == "running":
        parts = [Text(at_work(item)), quiet_for(item, now), Text(starts_a_sandbox(item), "dim")]
        head += [Text("  ") + line for line in flow([*filter(None, parts)], width - 2)]
    elif item.cut_off:
        head.append(Text(f"  {cut_off_at(item)}"))
    if item.unsaved:
        told = "Its last save failed. If it starts again, it makes again what it did since the one before"
        head += _indented(f"{told}: {item.unsaved}", width, "yellow")
    return head


def fact_lines(facts: Facts, width: int) -> list[Text]:
    return in_columns(*((Text(name, "dim"), fact) for name, fact in facts), width=width, indent=2)


def _indented(text: str, width: int, style: str = "", by: int = 2) -> list[Text]:
    return [Text(f"{' ' * by}{line}", style) for line in paragraphs(text, width - by)]


# What happened


def _timeline(parts: Sequence[Part], versions: Sequence[ItemVersion], now: float, width: int) -> list[Text]:
    """A row for each part, below the name of its step, with the version that it made. What did not pass has below it
    what was found."""
    made = {version.part.number: version for version in versions if version.part and version.part.number}
    alone = [version for version in versions if not version.part and version.by != "input"]
    of_step = {(version.run, version.step): version for version in alone}
    codes = {(part.run, part.step) for part in parts if not part.number}
    happened: list[_Row] = [*parts, *(version for version in alone if (version.run, version.step) not in codes)]
    happened.sort(key=lambda each: each.started_at if isinstance(each, Part) else each.at)

    short = short_ids(versions)
    spent = dict(zip(map(id, parts), costs(parts), strict=True))
    rows: list[Sequence[Text | str] | Text] = []
    rounds: dict[tuple[int, str], int] = {}
    run = 1
    for step, block in _blocks(happened):
        rounds[block[0].run, step] = n = rounds.get((block[0].run, step), 0) + 1
        note = "started again" if block[0].run != run else f"round {n}" if n > 1 else ""
        run = block[0].run
        rows += [Text(), Text.assemble((step, "bold"), (f"  {note}" if note else "", "dim"))]
        names = _names(block)
        for each, name in zip(block, names, strict=True):
            if isinstance(each, Part):
                version = made.get(each.number) if each.number else of_step.get((each.run, each.step))
                mark = Text.assemble("  ", _mark(each), f" {each.number or '':>2}")
                row = [mark, name, duration((each.ended_at or now) - each.started_at), spent[id(each)]]
            else:
                version, row = each, ["", name, "", ""]
            files = files_in_short(version.files) if version else ""
            rows.append([*row, files, Text(short[version.id], "dim") if version else ""])
            rows += _found(each, width) if isinstance(each, Part) else []
    return in_columns(*rows, right=(2, 3), width=width)


def _blocks(happened: Sequence[_Row]) -> list[tuple[str, list[_Row]]]:
    """What happened in one step, without a break. A loop stays together, also when others go on beside it. A step that
    is called again has a number behind its name, and here that begins another block."""
    blocks: list[tuple[str, list[_Row]]] = []
    of_call: dict[tuple[int, str, str | None], list[_Row]] = {}
    for each in happened:
        call, step = (each.run, each.step, each.call), clean(inner_step(each.step)).partition("#")[0]
        if each.call and call in of_call:
            of_call[call].append(each)
            continue
        if not blocks or blocks[-1][0] != step or blocks[-1][1][-1].run != each.run:
            blocks.append((step, []))
        blocks[-1][1].append(each)
        of_call[call] = blocks[-1][1]
    return blocks


def _names(block: Sequence[_Row]) -> list[str]:
    """Who made each row, with a number if there are several of that name, and the attempt if one was not enough."""
    who = {id(each): _agent(each) for each in block}
    calls = {name: [*dict.fromkeys(_call(each) for each in block if who[id(each)] == name)] for name in who.values()}
    names = []
    for each in block:
        name = who[id(each)]
        if len(calls[name]) > 1 and isinstance(each, Part) and each.agent:
            name += f" {calls[name].index(_call(each)) + 1}"
        if isinstance(each, Part) and each.attempt:
            alone = sum(_call(other) == _call(each) for other in block) == 1
            comma = "," if name[-1].isdigit() else ""
            name += "" if alone and each.passed else f"{comma} {each.attempt}/{each.attempts}"
        names.append(name)
    return names


def _agent(each: _Row) -> str:
    if isinstance(each, Part):
        return clean(each.agent) or ("checks" if each.number else "code")
    return {"command": "command", "check": "checks", "landing": "result"}.get(each.by, "code")


def _call(each: _Row) -> tuple[str, str | None, int]:
    """What tells two rows of one agent apart that are not attempts of one loop."""
    return each.step, each.call, 0 if each.call else id(each)


def _mark(part: Part) -> tuple[str, str]:
    return MARKS["waiting" if part.status == "stopped" else part.status]


def _found(part: Part, width: int) -> list[Text]:
    """What the checks found, what a service told, or how it was cut short, below its row."""
    lines: list[Text] = []
    shorts = [short for problem in those_that_stop(part.problems) if (short := Shortfall.read(problem))]
    if shorts:
        given = [f" {short.points} of {short.of}" if short.of > 1 else "" for short in shorts]
        each = [Text.assemble((clean(short.criterion), "yellow"), n) for short, n in zip(shorts, given, strict=True)]
        lines += flow(each, width - 10)
    lines += [Text(note) for result in part.results if " in all" in (note := points_of(result))]
    checks = [(Text(name, "yellow"), clean(problem)) for name, problem in _of_checks(part)]
    room = width - 12 - max((name.cell_len for name, _ in checks), default=0)
    lines += in_columns(*((name, "\n".join(first_lines(what, room, _LINES))) for name, what in checks), width=width - 9)
    if part.is_reply:
        lines += [Text(clean(reply.told), "dim") for reply in part.replies if reply.told]
    if part.outcome not in ("", "done") and (part.error or part.number):
        how = f"{part.outcome}: {clean(part.error)}" if part.error else part.outcome
        lines += map(Text, first_lines(how, width - 10, _LINES))
    return [Text(" " * 9) + line for line in lines]


def _of_checks(part: Part) -> list[tuple[str, str]]:
    """The problems that no rubric found, each with the check that did."""
    by = {problem: clean(result["name"]) for result in part.results for problem in result["problems"]}
    return [(by.get(problem, ""), problem) for problem in part.problems if not Shortfall.read(problem)]


# One attempt


def part_page(item: ItemState, part: Part, now: float, width: int, *, facts: Facts = ()) -> list[Text]:
    """What happened in an attempt, or in another part with a number: what passed, why the rest did not, and what each
    agent did."""
    what = f"attempt {part.attempt} of {part.attempts}" if part.attempt else _agent(part)
    title = [
        Text.assemble(_mark(part), " ", (clean(item.id), "bold")),
        Text(f"{what} in {clean(inner_step(part.step))}"),
    ]
    title += [Text(duration((part.ended_at or now) - part.started_at)), Text(cost(part))]
    page = [*flow(title, width), Text()]
    if part.outcome:
        how = {"rejected": "It was rejected", "failed": "It failed"}.get(part.outcome, "It was stopped")
        page += [*map(Text, paragraphs(f"{how}: {part.error}" if part.error else f"{how}.", width)), Text()]
    if part.results:
        page += [*_checks(part, width), Text()]
    for name, problem in _of_checks(part):
        page += [Text(name, "yellow"), *_indented(problem, width), Text()]
    for reply in part.replies:
        page += [*_reply(reply, now, width, is_verdict=part.passed is not None and reply.agent != part.agent), Text()]
    return [*page, *fact_lines(facts, width)] if facts else page[:-1]


def _checks(part: Part, width: int) -> list[Text]:
    """A row for each check and each criterion of a rubric, and below them what the judge says about the criteria, first
    of those that lack points."""
    rows: list[Sequence[Text | str]] = []
    said: dict[bool, list[Text]] = {True: [], False: []}
    for result in part.results:
        shorts = {
            short.criterion.rpartition(": ")[2]: short for short in map(Shortfall.read, result["problems"]) if short
        }
        reasons = result.get("reasons") or {}
        for criterion, given in (result["scores"] or {}).items():
            short = shorts.get(criterion)
            lacks = short is not None and not short.enough
            scored = f"{given} of {result['out_of']}" if result.get("out_of") else str(given)
            rows.append([_checked(criterion, passed=not lacks), scored, str(short.needs or "") if short else ""])
            title = Text.assemble((clean(criterion), "yellow" if lacks else "green"), (f"  {scored}", "dim"))
            said[lacks] += [Text(), title, *_indented(short.why if short else reasons.get(criterion, ""), width)]
            if short:
                quotes = "\n".join(map(clean, re.split(r'(?<="); ', short.quotes)))
                scale = Text("\n".join(paragraphs(short.asks, width - 11)), "dim")
                said[lacks] += [Text(), *fact_lines([("quoted", quotes), ("scale", scale)][not quotes :], width)]
        if not result["scores"]:
            not_run = "not run" if result["passed"] is None else ""
            rows.append([_checked(result["name"], passed=result["passed"]), not_run, ""])
    table = in_columns(*rows, names=["  check", "points", "needs"], right=(1, 2), width=width)
    notes = [Text(note) for result in part.results if " in all" in (note := points_of(result))]
    return [*table, *notes, *said[True], *said[False]]


def _checked(name: str, *, passed: bool | None) -> Text:
    mark = MARKS["waiting" if passed is None else "done" if passed else "rejected"]
    return Text.assemble(mark, " ", clean(name))


def _reply(reply: Reply, now: float, width: int, *, is_verdict: bool = False) -> list[Text]:
    """What an agent did. A judge ends with its verdict, which is JSON for minicomb. The page has all of it above."""
    lines = _who(reply, now, width) + _indented(reply.message, width, "dim")
    lines += [Text(f"  {clean(reply.told)}")] if reply.told else []
    lines += _did(reply, now, width, is_verdict=is_verdict)
    for kind, why in _NOT_KEPT.items():
        if reply.files and reply.files[kind]["count"]:
            lines += _indented(f"{why}: {listed(reply.files[kind], 20)}", width, "dim")
    return lines + (_indented(f"! {reply.error}", width, "red") if reply.error else [])


_NOT_KEPT = {
    "put_back": "put back, because its `writes` does not cover it",
    "left_out": "not kept, because its `writes` does not cover it, or no commit can have it",
}


def _who(reply: Reply, now: float, width: int) -> list[Text]:
    figures = [clean(reply.model.rpartition("/")[2]), duration((reply.ended_at or now) - reply.started_at)]
    return flow([Text(clean(reply.agent), "cyan"), *(Text(each, "dim") for each in figures if each)], width)


def _did(reply: Reply, now: float, width: int, *, is_verdict: bool = False, last: int | None = None) -> list[Text]:
    """What it wrote and used, and how long after its start. Or only the `last` lines of that, without a look at the
    others."""
    times = len(duration((reply.ended_at or now) - reply.started_at))
    room = width - times - 5
    lines: list[Text] = []
    for did in reversed(reply.did):
        if last is not None and len(lines) >= last:
            break
        if did.kind == "tool":
            name, _, used = clean(
                did.text if last is None else without_setting_up(f"→ {clean(did.text)}")[2:]
            ).partition(": ")
            these = [cut(f"{name:<5}  {used.removeprefix(f'{WORKSPACE}/')}", room)]
        elif did.kind == "retry":
            these = [Text(f"↻ {clean(did.text)}", "magenta")]
        elif is_verdict and did.text.rstrip("`\n ").endswith("}"):
            continue
        elif last is not None and is_json(did.text):
            these = [Text(WRITING, "dim")]
        else:
            some = did.text if last is None else "\n".join(did.text.strip().splitlines()[-last:])
            these = [Text(line) for line in paragraphs(some, room)]
        for n in range(len(these) - 1, -1, -1):
            start = pad("" if n else duration(did.at - reply.started_at), times + 2, right=True)
            lines.append(Text.assemble((start.plain, "dim"), "   ", these[n]))
            lines[-1].rstrip()
    lines.reverse()
    return lines if last is None else lines[-last:]


# Versions


_SHORT = 7
"""How much of the ID of a version is shown, as in Git, unless two begin with the same."""


def short_ids(versions: Sequence[ItemVersion]) -> dict[str, str]:
    """The beginning of each ID that no other version of the item has."""
    ids = {version.id for version in versions}
    size = next(size for size in range(_SHORT, 33) if len({id[:size] for id in ids}) == len(ids))
    return {id: id[:size] for id in ids}


def version_line(version: ItemVersion) -> str:
    """One that was just made."""
    who = _agent(version.part or version) if version.by != "input" else "the input"
    return cut(f"{version.id[:_SHORT]}   {who}   {files_in_short(version.files)}", ENDLESS).plain


def files_in_short(files: Mapping[str, Mapping[str, Any]], most: int = 2) -> Text:
    """The first names of the files that were added, changed and deleted, each kind with a sign of its own."""
    added, deleted = files["added"], files["deleted"]
    others = {*added["first"], *deleted["first"]}
    changed = dict[str, Any](
        count=files["changed"]["count"] - added["count"] - deleted["count"],
        first=[name for name in files["changed"]["first"] if name not in others],
    )
    told = []
    for sign, kind, style in (("+", added, "green"), ("~", changed, "yellow"), ("-", deleted, "red")):
        if kind["count"]:  # Of very many files, the event may have no name of this kind.
            names = listed(kind, most) if kind["first"] else many(kind["count"], "file")
            told.append(Text.assemble((sign, style), f" {names}"))
    return Text("  ").join(told)
