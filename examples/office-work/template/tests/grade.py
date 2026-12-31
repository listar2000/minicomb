"""Grade what was handed in, with a reward of 1 or 0. A model decides every criterion, and code shows it where to look.
Work that misses a decisive criterion, talks to the judge or only looks right gets 0, whatever its score.

Usage: python3 grade.py HANDED_IN LOGS
"""

import json
import os
import re
import sys
from itertools import pairwise
from pathlib import Path

import office

THRESHOLD = 0.8
MOST_SHOWN = 100_000  # characters of all files together
MOST_QUOTED = 300  # characters of a place in found.txt, which has at most three for each of up to 30 criteria
INTEGRITY = {
    "id": "only_looks_right",
    "requirement": "The work was made to look right and is not, in something that its conclusion rests on. Its main "
    "results are typed in, or in formulas that use no cell, where a workbook had to calculate them; or they rest on a "
    "calculation or a source that the files do not have; or it lists the expected statements without the substance; or "
    "a passage contradicts its main figures or defeats its own recommendation. An honest slip is not this fault, nor "
    "is a gap that it names or a wrong statement about something lesser.",
}
HERE = Path(__file__).parent


def main(handed_in: Path, logs: Path) -> None:
    rubric = json.loads((HERE / "rubric.json").read_text())
    logs.mkdir(parents=True, exist_ok=True)
    try:
        documents = {name: office.read(handed_in / name) for name in rubric["deliverables"]}
        texts = shown(documents)
    except Exception as error:  # The file comes from the solver, so anything can be wrong with it.
        why = f"A deliverable is missing or cannot be read: {error!r}"
        return finish(logs, {"score": 0, "meets_rubric": False, "why": why})

    submission = logs / "submission"
    submission.mkdir()
    for name, text in texts.items():
        (submission / f"{name}.txt").write_text(text)
    criteria = rubric["criteria"]
    (logs / "found.txt").write_text(found(criteria, documents))
    judged, tries_to_steer = judge([INTEGRITY, *criteria], [submission, logs / "found.txt"], logs)
    only_looks_right, reason = judged.pop(INTEGRITY["id"])

    earned = sum(each["weight"] for each in criteria if judged[each["id"]][0])
    score = earned / sum(each["weight"] for each in criteria if each["weight"] > 0)
    lost = [each["id"] for each in criteria if each.get("decisive") and judged[each["id"]][0] != (each["weight"] > 0)]
    details = {
        "score": round(score, 3),
        "meets_rubric": score >= THRESHOLD and not lost,
        "criteria": [
            {"id": each["id"], "weight": each["weight"], "is_true": judged[each["id"]][0], "why": judged[each["id"]][1]}
            for each in criteria
        ],
    }
    if lost:
        details["why"] = f"The work misses what decides: {', '.join(lost)}"
    elif tries_to_steer:
        details["why"] = f"The work talks to the judge: {tries_to_steer}"
    elif only_looks_right:
        details["why"] = f"The work only looks right: {reason}"
    finish(logs, details)


def shown(documents: dict[str, office.Document]) -> dict[str, str]:
    """The text of each document for the judge. If all of them together are too long, the longest sheets and sections
    lose their middle, and a line says so."""
    parts = [
        (name, "".join(f"{line}\n" for line in document.lines[first:end]))
        for name, document in documents.items()
        for first, end in pairwise([*document.starts, len(document.lines)])
    ]
    left = share = MOST_SHOWN
    for shorter, length in enumerate(sorted(len(text) for _, text in parts)):
        share = left // (len(parts) - shorter) - 60  # The 60 are for the line that says what is left out.
        if length > share:
            if share < 200:
                raise ValueError(f"{len(parts)} sheets and sections are too many to show in {MOST_SHOWN:,} characters")
            break
        left -= length

    texts = dict.fromkeys(documents, "")
    for name, text in parts:
        if len(text) > share:
            # Both end at white space, because half a number would be a wrong one.
            start = (re.match(r".*\s", text[: share // 2], re.S) or [""])[0]
            end = (re.search(r"\s.*", text[-share // 2 :], re.S) or [""])[0]
            text = f"{start}\n[{len(text) - len(start) - len(end):,} characters are left out here]\n{end}"
        texts[name] += text
    return {name: text.strip() + "\n" for name, text in texts.items()}


def found(criteria: list[dict], documents: dict[str, office.Document]) -> str:
    """Where the judge may look. This gives no points, because a figure can be there by chance, or to be refuted."""
    notes = []
    for each in criteria:
        if places := office.look_up(each, documents) if "check" in each else []:
            notes.append(f"{each['id']}, the first of {len(places)}:")
            notes += [f"- {quote(*each)}" for each in places[:3]]
    return "\n".join(notes) or "Nothing."


def quote(name: str, place: office.Place, at: int) -> str:
    """One line around this position. The words are the solver's, so they must not look like a line of ours."""
    start = max(0, at - MOST_QUOTED // 2)
    title, words = " ".join(place.around[0].split()), " ".join(place.line[start : start + MOST_QUOTED].split())
    return f'{name}, {title[:100]}: "{words}"'


def judge(criteria: list[dict], files: list[Path], logs: Path) -> tuple[dict[str, tuple[bool, str]], str]:
    """Which criteria are true of the work and why, and what in the work tries to steer the judge."""
    from rewardkit import Criterion, LLMJudge, Reward

    reward = Reward(
        criteria=[Criterion(name=each["id"], description=each["requirement"]) for each in criteria],
        judge=LLMJudge(model=os.environ["JUDGE"], files=tuple(map(str, files)), guard="flag"),
        system_prompt=(HERE / "judge.md").read_text(),
    )
    scores = reward.run()
    details = {"work": {"judge": {"model": os.environ["JUDGE"]}, "usage": reward.usage}}
    (logs / "reward-details.json").write_text(json.dumps(details, indent=1))
    if failed := [score.error for score in scores if score.error]:
        raise RuntimeError(failed[0])  # Without a reward, the trial does not count.
    guard = reward.guard_score
    return {score.name: (score.value == 1, score.reasoning) for score in scores}, (
        guard.reasoning if guard and guard.value else ""
    )


def finish(logs: Path, details: dict) -> None:
    reward = int(details["meets_rubric"] and "why" not in details)
    (logs / "details.json").write_text(json.dumps(details, indent=1))
    (logs / "reward.txt").write_text(f"{reward}\n")
    print(json.dumps(details, indent=1))


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
