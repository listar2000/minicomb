"""The page of an item: a row for each part of its work, and what stopped it. And the page of one of these parts, with
what each agent did in it and what the checks found."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from itertools import pairwise
from typing import Any

from rich.text import Text

from minicomb.cli.run_page import ROOM, at_work, cut_off_at
from minicomb.cli.text import (
    MARKS,
    READABLE,
    clean,
    cost,
    cut,
    duration,
    flow,
    in_short,
    many,
    pad,
    tokens,
    wrap,
)
from minicomb.engine.events import ItemState, Status
from minicomb.engine.history import Part, Spent, Turn
from minicomb.engine.shortfall import Shortfall


def item_page(
    item: ItemState, parts: Sequence[Part], now: float, width: int, *, lines: int | None = None
) -> list[Text]:
    """What happened to an item, in what order, and what the last checks found, with each problem whole or cut after so
    many `lines`."""
    page = [*_head(item, now, width), Text()]
    if parts:
        page += [*_rows(parts, now, width), Text()]
    if item.problems:
        page += [*problem_lines(item.problems, width, lines), Text()]
    return page


def live_item_page(item: ItemState, parts: Sequence[Part], now: float, width: int, height: int) -> list[Text]:
    """The page while the item runs: what happened to it, and as much of what its agent does as fits below."""
    page = [*_head(item, now, width), Text()]
    if not parts:
        return page
    rows = _rows(parts, now, width)
    room = max((height - len(page)) // 2, 4)
    if len(rows) > room:
        rows = [rows[0], Text("  …", "dim"), *rows[2 - room :]]
    page += [*rows, Text()]
    if turns := [turn for part in parts for turn in part.turns if part.ended_at is None]:
        page.append(_who(turns[-1], now, width)[0])
        page += _did(turns[-1], width, last=max(height - len(page), 1))
    return page


def _head(item: ItemState, now: float, width: int) -> list[Text]:
    mark, style = MARKS[item.status]
    seconds = item.cut_off.seconds if item.cut_off else (item.ended_at or now) - (item.started_at or now)
    figures = [Text(duration(seconds)), Text(cost(item)), Text(f"{tokens(item.tokens)} tokens", "dim")]
    name = Text.assemble((mark, style), " ", (clean(item.id), "bold"))
    head = flow([name, Text(item.status, style), *figures], width)
    if item.status == "running" or item.cut_off:
        head += flow([Text(f"  {cut_off_at(item) if item.cut_off else at_work(item)}".rstrip())], width)
    reason = item.reason or ""
    if item.problems and reason.endswith(item.problems[0]):  # They stand below.
        reason = reason.removesuffix(item.problems[0]).rstrip().removesuffix(":")
    return head + [Text(f"  {line}") for line in paragraphs(reason, width - 2)]


# The rows


def _rows(parts: Sequence[Part], now: float, width: int) -> list[Text]:
    """A row for each part. A column that would say nothing is left out."""
    names = ["", "", "step", "agent", "attempt", "time", "cost", ""]
    rows = [[*_row(part, now)] for part in parts]
    used = [n for n in range(len(names)) if n in (0, len(names) - 1) or any(row[n] for row in rows)]
    if len({row[2].plain for row in rows}) == 1:
        used.remove(2)
    table = [[Text(names[n], "dim") for n in used], *([row[n] for n in used] for row in rows)]
    widths = [max(cell.cell_len for cell in column) for column in zip(*table, strict=True)]

    beside = width - 2 - sum(widths[:-1]) - 3 * len(widths[:-1]) + 2
    lines = []
    runs = [None, *(part.run for part in parts)]
    for row, (before, run) in zip(table, [(None, None), *pairwise(runs)], strict=True):
        if before not in (None, run):
            lines.append(Text("  started again", "dim"))
        line = Text()
        for n, cell, size in zip(used[:-1], row[:-1], widths[:-1], strict=True):
            line.append_text(pad(cell, size, right=n in (1, 5, 6))).append(" " if n == 0 else "   ")
        if beside >= ROOM:
            line.append_text(cut(row[-1], beside))
        line.rstrip()
        lines.append(line)
        if row[-1] and beside < ROOM:
            lines.append(Text("    ").append_text(cut(row[-1], width - 6)))
    return lines


def _row(part: Part, now: float) -> list[Text]:
    return [
        Text(*MARKS[_status(part)]),
        Text(str(part.number) if part.number else "", "bold"),
        Text(_step(part)),
        Text(clean(part.agent)) if part.agent or not part.number else Text("checks", "dim"),
        Text(f"{part.attempt}/{part.attempts}" if part.attempt else ""),
        Text(duration((part.ended_at or now) - part.started_at)),
        Text(cost(part) if part.number and (part.tokens or part.cost_usd or part.some_cost_unknown) else ""),
        _found(part),
    ]


def _step(part: Part) -> str:
    """Without the pipeline's own step, which is around all of them."""
    outer, _, inner = part.step.partition("/")
    return clean(inner or outer)


def _status(part: Part) -> Status:
    if part.ended_at is None:
        return "running"
    if part.outcome:
        return "waiting" if part.outcome == "stopped" else part.outcome
    return "rejected" if part.passed is False else "done"


def _found(part: Part) -> Text:
    """In one line, what the checks said, how the trials went, or how it was cut short."""
    if part.problems:
        return Text(in_short(part.problems))
    said = [_trials(turn.trials) for turn in part.turns if turn.trials]
    if part.passed:
        said.append("passed")
    elif part.outcome and part.number:
        said.append(f"{part.outcome}: {part.error}".partition("\n")[0] if part.error else part.outcome)
    elif not said and part.turns and part.ended_at:
        said.append(_last_words(part.turns[-1]).partition("\n")[0])
    return Text(clean(", ".join(said)), "dim")


def _trials(trials: Mapping[str, int]) -> str:
    if "passed" not in trials:
        return f"{trials['ended']} of {trials['trials']} trials ended"
    invalid = trials["trials"] - trials["valid"]
    return f"{trials['passed']} of {many(trials['valid'], 'trial')} passed" + (
        f", {invalid} invalid" if invalid else ""
    )


def _last_words(turn: Turn) -> str:
    return next((text.strip() for kind, text in reversed(turn.did) if kind == "text" and text.strip()), "")


# One part


def part_page(item: ItemState, part: Part, now: float, width: int) -> list[Text]:
    """What happened in a part: what each agent did, one after the other, and then what the checks found."""
    mark, style = MARKS[_status(part)]
    attempt = f"attempt {part.attempt} of {part.attempts}" if part.attempt else ""
    title = [clean(item.id), str(part.number), _step(part), attempt, duration((part.ended_at or now) - part.started_at)]
    head = Text("   ").join([Text(text) for text in title if text])
    page = [Text.assemble((mark, style), " ", head), Text()]
    for turn in part.turns:
        page += [*_turn(turn, now, width, is_verdict=part.passed is not None and turn.agent != part.agent), Text()]
    if part.results:
        page += [*flow([_result(result) for result in part.results], min(width, READABLE)), Text()]
    if part.problems:
        page += [*problem_lines(part.problems, width), Text()]
    if good := _good(part, width):
        page += [*good, Text()]
    if part.outcome:
        how = {"rejected": "It was rejected", "failed": "It failed"}.get(part.outcome, "It was stopped")
        page += [Text(line) for line in paragraphs(f"{how}: {part.error}" if part.error else f"{how}.", width)]
        page.append(Text())
    return page


def _turn(turn: Turn, now: float, width: int, *, is_verdict: bool = False) -> list[Text]:
    """What an agent did. A judge ends with its verdict, which is JSON for minicomb. The page has all of it below."""
    lines = _who(turn, now, width)
    if turn.trials:
        lines.append(Text(f"  {_trials(turn.trials)}"))
    lines += _did(turn, width, is_verdict=is_verdict)
    if turn.error:
        lines += [Text(f"  ! {line}", MARKS["failed"][1]) for line in paragraphs(turn.error, width - 4)]
    return lines


def _who(turn: Turn, now: float, width: int) -> list[Text]:
    used = sum(kind == "tool" for kind, _ in turn.did)
    figures = [duration((turn.ended_at or now) - turn.started_at), cost(turn), f"{tokens(turn.tokens)} tokens"]
    figures += [many(used, "tool call")] if used else []
    return flow([Text(clean(turn.agent), "bold cyan"), *(Text(each, "dim") for each in figures)], width)


def _did(turn: Turn, width: int, *, is_verdict: bool = False, last: int | None = None) -> list[Text]:
    """What it wrote and used, or only the `last` lines of that, without a look at the others."""
    lines: list[Text] = []
    for kind, text in reversed(turn.did):
        if last is not None and len(lines) >= last:
            break
        if kind == "tool":
            lines.append(cut(Text(f"  → {clean(text)}", "dim"), width))
        elif kind == "retry":
            lines.append(Text(f"  ↻ {clean(text)}", "magenta"))
        elif not (is_verdict and text.strip().endswith("}")):
            some = text if last is None else "\n".join(text.strip().splitlines()[-last:])
            lines += [Text(f"  {line}") for line in reversed(paragraphs(some, width - 2))]
    lines.reverse()
    return lines if last is None else lines[-last:]


def _result(result: Mapping[str, Any]) -> Text:
    """A check, whether it passed, and for a rubric its points."""
    mark = MARKS["waiting" if result["passed"] is None else "done" if result["passed"] else "rejected"]
    scores = (result["scores"] or {}).values()
    text = f" {clean(result['name'])}" + (f" {_points(sum(scores), result, len(scores))}" if scores else "")
    return Text.assemble(mark, text, (" not run" if result["passed"] is None else "", "dim"))


def _points(points: int, result: Mapping[str, Any], criteria: int = 1) -> str:
    """Only a criterion that lacks some says how many there are."""
    for problem in result.get("problems", ()):
        if short := Shortfall.read(problem):
            return f"{points} of {criteria * short.of} points"
    return many(points, "point")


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
    """Each problem, first what was found and then what was asked for."""
    page: list[Text] = []
    for problem in problems:
        short = Shortfall.read(problem)
        if short is None:
            page += _limited([Text(f"  {line}") for line in paragraphs(problem, width - 2)], lines)
            continue
        needs = ", which is enough" if short.enough else f", and it needs {short.needs}" if short.needs else ""
        name = Text.assemble((clean(short.criterion), "bold yellow"), f"   {short.points} of {short.of} points{needs}")
        found = [Text(f"  {line}") for line in paragraphs(short.why, width - 2)]
        asked = [Text(f"  {line}", "dim") for line in paragraphs(f'asked for: "{short.asks}"', width - 2)]
        quotes = [Text(f"  {line}", "dim") for line in paragraphs(f"quotes: {short.quotes}", width - 2)]
        page += [Text()] if page else []
        page += [name, *_limited([*found, *asked, *(quotes if short.quotes else [])], lines)]
    return page


def _limited(lines: list[Text], count: int | None) -> list[Text]:
    if count is None or len(lines) <= count:
        return lines
    last = lines[count - 1].copy()
    last.append("…")
    return [*lines[: count - 1], last]


def paragraphs(text: str, width: int) -> list[str]:
    """What someone wrote, wrapped, with its own lines. In a pipe, each of them stays whole."""
    width = width if width > READABLE * 100 else min(width, READABLE)
    return [line for each in text.strip().splitlines() for line in wrap(clean(each), width)]


def spent_by_agent(parts: Sequence[Part]) -> dict[str, Spent]:
    """What each agent, LLM and solver of an item spent, over all its runs. The task's own solution uses no model."""
    spent: dict[str, Spent] = {}
    for turn in (turn for part in parts for turn in part.turns):
        each = spent.setdefault(turn.agent, Spent())
        each.tokens += turn.tokens
        each.cost_usd += turn.cost_usd
        each.some_cost_unknown |= turn.some_cost_unknown
    return {agent: each for agent, each in spent.items() if each != Spent()}
