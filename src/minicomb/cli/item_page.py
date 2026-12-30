"""The page of an item: a row for each part of its work, and what stopped it. And the page of one of these parts, with
what each agent did in it and what the checks found."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from itertools import pairwise
from typing import Any

from rich.text import Text

from minicomb.cli.run_page import at_work, cut_off_at, quiet_for, starts_a_sandbox, too_many
from minicomb.cli.text import (
    MARKS,
    READABLE,
    WRITING,
    clean,
    cost,
    cut,
    duration,
    flow,
    in_columns,
    in_short,
    inner_step,
    is_json,
    listed,
    many,
    needed_in_all,
    pad,
    points_of,
    reason_of,
    tokens,
    who,
    without_setting_up,
    wrap,
)
from minicomb.cli.version_page import files_in_short, version_lines
from minicomb.engine.events import ItemState
from minicomb.engine.parts import ItemVersion, Part, Reply
from minicomb.engine.shortfall import Shortfall


def item_page(
    item: ItemState,
    parts: Sequence[Part],
    now: float,
    width: int,
    *,
    versions: Sequence[ItemVersion] = (),
    lines: int | None = None,
) -> list[Text]:
    """What happened to an item, in what order, the versions of its files, and what the last checks found, with each
    problem whole or cut after so many `lines`, without what was asked for."""
    page = [*_head(item, now, width), Text()]
    if parts:
        names, *rows = _rows(parts, now, width)
        page += [*names, *(line for row in rows for line in row), Text()]
    if versions:
        page += [*version_lines(versions, width), Text()]
    if item.problems:
        if needed := needed_in_all(item):
            page += [*(Text(line) for line in paragraphs(needed, width)), Text()]
        page += [*problem_lines(item.problems, width, lines), Text()]
    return page


def live_item_page(item: ItemState, parts: Sequence[Part], now: float, width: int, height: int) -> list[Text]:
    """The page while the item runs: what happened to it, and as much of what its agents did last as fits below."""
    page = [*_head(item, now, width), Text()]
    if not parts:
        return page
    names, *rows = _rows(parts, now, width)
    room = max((height - len(page)) // 2, 4) - 1
    earlier = too_many([len(row) for row in reversed(rows)], room)
    page += [*names, *([Text(f"  … {earlier} earlier", "dim")] if earlier else [])]
    page += [*(line for row in rows[earlier:] for line in row), Text()]
    room = height - len(page)
    said: list[Text] = []
    for reply in reversed([reply for part in parts for reply in part.replies if part.ended_at is None]):
        who = _who(reply, now, width)
        if said and len(who) + 2 > room - len(said):  # It has to have a line of its own, and an empty one behind it.
            break
        did = _did(reply, now, width, last=max(room - len(said) - len(who) - bool(said), 1))
        said = [*who, *did, *([Text()] if said else []), *said]
    return page + said


def _head(item: ItemState, now: float, width: int) -> list[Text]:
    mark, style = MARKS[item.status]
    figures = [Text(duration(item.seconds(now))), Text(cost(item)), Text(f"{tokens(item.tokens)} tokens", "dim")]
    if item.machines_lost:
        figures.append(Text(f"{many(item.machines_lost, 'machine')} lost", "yellow"))
    name = Text.assemble((mark, style), " ", (clean(item.id), "bold"))
    head = flow([name, Text(item.status, style), *figures], width)
    if item.status == "running":
        waits = quiet_for(item, now), Text(starts_a_sandbox(item), "dim")
        head += flow([*filter(None, (Text(f"  {at_work(item)}".rstrip()), *waits))], width)
    elif item.cut_off:
        head.append(Text(f"  {cut_off_at(item)}"))
    if item.unsaved:
        told = "Its last save failed. If it starts again, it makes again what it did since the one before"
        head += [Text(f"  {line}", "yellow") for line in paragraphs(f"{told}: {item.unsaved}", width - 2)]
    reason = reason_of(item)
    if reason in item.problems:  # They stand below.
        return head
    return head + [Text(f"  {line}") for line in paragraphs(reason, width - 2)]


# The rows


def _rows(parts: Sequence[Part], now: float, width: int) -> list[list[Text]]:
    """The names of the columns, and a row for each part. What was found stands below it if there is too little room
    beside it. A column that would say nothing is left out."""
    names = ["", "", "step", "agent", "attempt", "time", "cost", ""]
    rows = [[*_row(part, now)] for part in parts]
    used = [n for n in range(len(names)) if n in (0, len(names) - 1) or any(row[n] for row in rows)]
    if len({row[2].plain for row in rows}) == 1:
        used.remove(2)
    table = [[Text(names[n], "dim") for n in used], *([row[n] for n in used] for row in rows)]
    widths = [max(cell.cell_len for cell in column) for column in zip(*table, strict=True)]

    beside = width - 2 - sum(widths[:-1]) - 3 * len(widths[:-1]) + 2
    rows_of_lines: list[list[Text]] = []
    runs = [None, *(part.run for part in parts)]
    for row, (before, run) in zip(table, [(None, None), *pairwise(runs)], strict=True):
        lines = [Text("  started again", "dim")] if before not in (None, run) else []
        line = Text()
        for n, cell, size in zip(used[:-1], row[:-1], widths[:-1], strict=True):
            line.append_text(pad(cell, size, right=n in (1, 5, 6))).append(" " if n == 0 else "   ")
        fits = not row[-1] or row[-1].cell_len <= beside
        if fits:
            line.append_text(cut(row[-1], beside))
        line.rstrip()
        lines.append(line)
        if not fits and row[-1].plain != "passed":  # The mark says that already.
            lines.append(Text("    ").append_text(cut(row[-1], width - 6)))
        rows_of_lines.append(lines)
    return rows_of_lines


def _row(part: Part, now: float) -> list[Text]:
    return [
        Text(*_mark(part)),
        Text(str(part.number) if part.number else "", "bold"),
        Text(clean(inner_step(part.step))),
        Text(who(part.agent, part.call)) if part.agent or not part.number else Text("checks", "dim"),
        Text(f"{part.attempt}/{part.attempts}" if part.attempt else ""),
        Text(duration((part.ended_at or now) - part.started_at)),
        Text(cost(part) if part.number and (part.tokens or part.cost_usd or part.some_cost_unknown) else ""),
        _found(part),
    ]


def _mark(part: Part) -> tuple[str, str]:
    return MARKS["waiting" if part.status == "stopped" else part.status]


def _found(part: Part) -> Text:
    """In one line, what the checks said, how the trials went, or how it was cut short."""
    if part.problems:
        skipped = [clean(result["name"]) for result in part.results if result["passed"] is None]
        return Text(in_short(part.problems) + (f"; {', '.join(skipped)} not run" if skipped else ""))
    # Those of a check, such as `oracle_passes`, are what it found out, and not how the attempt went.
    said = [_trials(reply.trials) for reply in part.replies if reply.trials and part.is_reply]
    said += [reply.told for reply in part.replies if reply.told and part.is_reply]
    if part.passed:
        said.append("passed")
    elif part.outcome and part.number:
        said.append(f"{part.outcome}: {part.error}".partition("\n")[0] if part.error else part.outcome)
    elif not said and part.replies and part.ended_at:
        words = _last_words(part.replies[-1])
        said.append(" ".join(words.split()) if is_json(words) else words.partition("\n")[0])
    return Text(clean(", ".join(said)), "dim")


def _trials(trials: Mapping[str, int]) -> str:
    if "passed" not in trials:
        return f"{trials['ended']} of {trials['trials']} trials ended"
    invalid = trials["trials"] - trials["valid"]
    return f"{trials['passed']} of {many(trials['valid'], 'trial')} passed" + (
        f", {invalid} invalid" if invalid else ""
    )


def _last_words(reply: Reply) -> str:
    return next((did.text.strip() for did in reversed(reply.did) if did.kind == "text" and did.text.strip()), "")


# One part


def part_page(item: ItemState, part: Part, now: float, width: int) -> list[Text]:
    """What happened in a part: what each agent did, one after the other, and then what the checks found."""
    mark, style = _mark(part)
    attempt = f"attempt {part.attempt} of {part.attempts}" if part.attempt else ""
    found = many(len(part.problems), "problem") if part.problems else "passed" if part.passed else part.outcome
    title = [
        f"row {part.number}",
        clean(inner_step(part.step)),
        attempt,
        duration((part.ended_at or now) - part.started_at),
        cost(part),
    ]
    name = Text.assemble((mark, style), " ", (clean(item.id), "bold"))
    page = flow([name, *filter(None, [Text(found, style), *map(Text, title)])], width)
    page.append(Text())
    for reply in part.replies:
        page += [*_reply(reply, now, width, is_verdict=part.passed is not None and reply.agent != part.agent), Text()]
    if part.results:
        page += flow([_result(result) for result in part.results], min(width, READABLE))
        for points in filter(None, map(points_of, part.results)):
            page += [Text(line) for line in paragraphs(points, width)]
        page.append(Text())
    if part.problems:
        page += [*problem_lines(part.problems, width), Text()]
    if good := _good(part, width):
        page += [*good, Text()]
    if part.outcome:
        how = {"rejected": "It was rejected", "failed": "It failed"}.get(part.outcome, "It was stopped")
        page += [Text(line) for line in paragraphs(f"{how}: {part.error}" if part.error else f"{how}.", width)]
        page.append(Text())
    return page


def _reply(reply: Reply, now: float, width: int, *, is_verdict: bool = False) -> list[Text]:
    """What an agent did. A judge ends with its verdict, which is JSON for minicomb. The page has all of it below."""
    lines = _who(reply, now, width)
    lines += [Text(f"  {line}", "dim") for line in paragraphs(reply.message, width - 2)]
    if reply.told:
        lines.append(Text(f"  {clean(reply.told)}"))
    if reply.trials:
        lines.append(Text(f"  {_trials(reply.trials)}"))
    lines += _did(reply, now, width, is_verdict=is_verdict)
    if reply.files and reply.files["changed"]["count"]:
        lines += in_columns((Text("  files", "dim"), files_in_short(reply.files, 20)), width=width)
    for kind in ("put_back", "left_out"):
        if reply.files and reply.files[kind]["count"]:
            told = f"{_FILES[kind]}: {listed(reply.files[kind], 20)}"
            lines += [Text(f"  {line}", "dim") for line in wrap(told, width - 2)]
    if reply.error:
        lines += [Text(f"  ! {line}", MARKS["failed"][1]) for line in paragraphs(reply.error, width - 4)]
    return lines


_FILES = {
    "put_back": "put back, because its `writes` does not cover it",
    "left_out": "not kept, because its `writes` does not cover it, or no commit can have it",
}


def _who(reply: Reply, now: float, width: int) -> list[Text]:
    used = sum(did.kind == "tool" for did in reply.did)
    figures = [clean(reply.model)] if reply.model else []
    figures.append(duration((reply.ended_at or now) - reply.started_at))
    if reply.tokens or reply.cost_usd or reply.some_cost_unknown:  # The runs of a task's own solution use no model.
        figures += [cost(reply), f"{tokens(reply.tokens)} tokens"]
    figures += [many(used, "tool call")] if used else []
    return flow([Text(clean(reply.agent), "bold cyan"), *(Text(each, "dim") for each in figures)], width)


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
            tool = f"→ {clean(did.text)}"
            these = [cut(Text(tool if last is None else without_setting_up(tool), "dim"), room)]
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


def _result(result: Mapping[str, Any]) -> Text:
    """A check, whether it passed, and for a rubric its points, if it does not tell them itself."""
    mark = MARKS["waiting" if result["passed"] is None else "done" if result["passed"] else "rejected"]
    scores = () if points_of(result) else (result["scores"] or {}).values()
    text = f" {clean(result['name'])}" + (f" {_points(sum(scores), result, len(scores))}" if scores else "")
    return Text.assemble(mark, text, (" not run" if result["passed"] is None else "", "dim"))


def _points(points: int, result: Mapping[str, Any], criteria: int = 1) -> str:
    """A check of one's own may give points without saying of how many."""
    out_of = result.get("out_of")
    return f"{points} of {criteria * out_of} points" if out_of else many(points, "point")


def _good(part: Part, width: int) -> list[Text]:
    """The criteria that no problem is about, with what the judge says for them."""
    lines: list[Text] = []
    for result in part.results:
        lacking = [short.criterion for problem in result["problems"] if (short := Shortfall.read(problem))]
        for criterion, points in (result["scores"] or {}).items():
            if not any(name == criterion or name.endswith(f": {criterion}") for name in lacking):
                lines += [Text()] if lines else []
                lines.append(Text.assemble((clean(criterion), "bold green"), f"   {_points(points, result)}"))
                reason = (result.get("reasons") or {}).get(criterion, "")
                lines += [Text(f"  {line}", "dim") for line in paragraphs(reason, width - 2)]
    return lines


# Problems


def problem_lines(problems: Sequence[str], width: int, lines: int | None = None) -> list[Text]:
    """Each problem, first what was found and then what was asked for. With a number of `lines`, only the first, in so
    many lines, or in one if it does not stop the item."""
    page: list[Text] = []
    for problem in problems:
        short = Shortfall.read(problem)
        if short is None:
            page += _indented(problem, width, lines)
            continue
        needs = ", which is enough" if short.enough else f", and it needs {short.needs}" if short.needs else ""
        page += [Text()] if page else []
        page.append(
            Text.assemble((clean(short.criterion), "bold yellow"), f"   {short.points} of {short.of} points{needs}")
        )
        page += _indented(short.why, width, 1 if lines and short.enough else lines)
        if lines is None:
            page += _indented(f'asked for: "{short.asks}"', width, style="dim")
            page += _indented(f"quotes: {short.quotes}", width, style="dim") if short.quotes else []
    return page


def _indented(text: str, width: int, lines: int | None = None, style: str = "") -> list[Text]:
    all_lines = paragraphs(text, width - 2)
    kept = all_lines[:lines]
    if len(kept) < len(all_lines):
        kept[-1] = cut(f"{kept[-1]}…", width - 2).plain
    return [Text(f"  {line}", style) for line in kept]


def paragraphs(text: str, width: int) -> list[str]:
    """What someone wrote, wrapped, with its own lines. In a pipe, each of them stays whole."""
    width = width if width > READABLE * 100 else min(width, READABLE)
    return [line for each in text.strip().splitlines() for line in wrap(clean(each), width)]
