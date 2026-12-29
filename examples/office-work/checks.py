"""What code can decide about a task before a judge reads it. With `unchanged` and the format of the rubric, these are
the eight validators of the quality gate."""

import json
import re
from itertools import pairwise
from pathlib import PurePosixPath

from minicomb import Workspace, check, open_sandbox

REQUEST = "task/instruction.md"
REFERENCES = "task/environment/files/"
GOLDEN = "task/solution/deliverables/"
RUBRIC = "task/tests/rubric.json"
READER = "task/tests/office.py"

FORMATS = (".docx", ".xlsx", ".pptx", ".pdf", ".csv", ".md", ".txt")
TELLTALE_NAME = re.compile(  # Not a "resolution" or a "dissolution", and not the "unexpected".
    r"(?<![a-z])seed|golden|(?<!re)(?<!dis)solution|answer|rubric|(?<!un)expected", re.I
)
TELLTALE = re.compile(r"\b(rubrics?|grad(?:er|ed|ing)|golden|benchmark|criteri(?:on|a) weights?|you are an?)\b", re.I)


@check
def two_to_five_references(ws: Workspace, seed: str):
    names = ws.files(REFERENCES)
    if not 2 <= len(names) <= 5:
        yield f"{REFERENCES} has {len(names)} files. The seed and one to four more documents belong there."
    for name in names:
        path = PurePosixPath(name)
        if path.suffix not in FORMATS:
            yield f"{name}: use one of {', '.join(FORMATS)}"
        if path.name != seed and TELLTALE_NAME.search(path.stem):
            yield f"{name}: nobody at an office would call a file that; give it the name it would have there"


@check
def request_reads_like_one(ws: Workspace):
    request = ws.read(REQUEST)
    if not 50 <= len(request.split()) <= 600:
        yield f"{REQUEST} has {len(request.split())} words; a manager's request has 50 to 600"
    for name in ("/app/files", *(f"/app/deliverables/{name}" for name in ws.json(RUBRIC)["deliverables"])):
        if name not in request:
            yield f"{REQUEST} does not mention {name}, so nobody can know where to look or what to hand in"
    if found := TELLTALE.search(request):
        yield f"{REQUEST} says {found[0]!r}. A manager writes to a colleague and knows nothing of a test."


@check
def rubric_is_weighted(ws: Workspace, facts: float):
    """Code can look up at least the share `facts` of the points, and each file has at least half of an even share."""
    rubric = ws.json(RUBRIC)
    handed_in = [PurePosixPath(name).name for name in ws.files(GOLDEN)]
    if sorted(handed_in) != sorted(rubric["deliverables"]):
        yield f"{GOLDEN} holds {sorted(handed_in)}, but the rubric's `deliverables` are {rubric['deliverables']}"

    criteria = rubric["criteria"]
    if not 12 <= len(criteria) <= 30:
        yield f"{RUBRIC} has {len(criteria)} criteria; it needs 12 to 30"
    for one, other in pairwise(sorted(each["id"] for each in criteria)):
        if one == other:
            yield f"{RUBRIC}: two criteria are called {one}"
    seen: dict[str, str] = {}
    for each in criteria:
        asked = json.dumps(each.get("check") or each["requirement"], sort_keys=True)
        if asked in seen:
            yield f"{RUBRIC}: {each['id']} checks the same as {seen[asked]}"
        seen[asked] = each["id"]
        if (file := each.get("file")) and file not in rubric["deliverables"]:
            yield f"{RUBRIC}: {each['id']} is about {file}, which is not a deliverable"
        for word in each.get("check", {}).get("near", ()):
            try:
                re.compile(word)
            except re.error as error:
                yield f"{RUBRIC}: {each['id']}: {word!r} in `near` is not a regular expression: {error}"

    earned = {each["id"]: each["weight"] for each in criteria if each["weight"] > 0}
    total = sum(earned.values())
    if len(earned) == len(criteria):
        yield f"{RUBRIC} has no penalty: add a criterion with a negative weight for a mistake that would do harm"
    for name, weight in earned.items():
        if weight > total / 5:
            yield f"{RUBRIC}: {name} alone is worth {weight} of {total} points; no criterion may have more than a fifth"
    decisive = [each["id"] for each in criteria if each.get("decisive")]
    if not 1 <= len(decisive) <= 8:
        yield f"{RUBRIC} marks {decisive} as `decisive`; mark the one to eight criteria without which the work is wrong"
    for name in rubric["deliverables"]:
        points = sum(each["weight"] for each in criteria if each["weight"] > 0 and each.get("file") == name)
        if points < total / len(rubric["deliverables"]) / 2:
            yield f"{RUBRIC}: criteria whose `file` is {name} have {points} of {total} points, too few for a whole file"
    if missing := {"content", "structure", "functionality", "presentation"} - {each["kind"] for each in criteria}:
        yield f"{RUBRIC} has no criterion of the kind {' or '.join(sorted(missing))}"
    by_code = sum(each["weight"] for each in criteria if "check" in each and each["weight"] > 0)
    if by_code < facts * total:
        yield f"{RUBRIC}: criteria with a `check` have {by_code} of {total} points; they need at least {facts:.0%}"


@check(keeps="text/")
async def every_file_opens(ws: Workspace):
    """Leaves each document as text in `text/`, and beside them which facts code finds, for whoever reads next."""
    ws.remove("text/")
    office = f"python3 /work/{READER}"
    async with open_sandbox() as sandbox:
        await sandbox.upload(ws.path, "/work")
        for folder, into in ((REFERENCES, "references"), (GOLDEN, "deliverables")):
            read = await sandbox.exec(f"{office} text /work/{folder} /work/text/{into}", timeout_s=600)
            if read.exit_code:
                yield f"A file in {folder} does not open: {read.stderr.strip()[-600:]}"
            for error in read.stdout.splitlines():
                yield f"{folder}{error}"
            facts = await sandbox.exec(f"{office} facts /work/{RUBRIC} /work/{folder}", timeout_s=600)
            if facts.exit_code:
                yield f"The checks in {RUBRIC} do not run on {folder}: {facts.stderr.strip()[-600:]}"
            await sandbox.exec(f"cat > /work/text/facts-{into}.json", stdin=facts.stdout)
        await sandbox.download("/work/text", ws.path / "text")


@check
def facts_tell_good_from_bad(ws: Workspace):
    """Code finds each fact in the golden deliverables, and few of them in the references, where they need no work."""
    criteria = {each["id"]: each for each in ws.json(RUBRIC)["criteria"] if "check" in each}
    golden, copied = ws.json("text/facts-deliverables.json"), ws.json("text/facts-references.json")
    for name, is_there in golden.items():
        if not is_there and criteria[name]["weight"] > 0:  # A wrong figure may be there, to refute it.
            yield (
                f"{RUBRIC}: {name} is not found in the golden deliverables: {json.dumps(criteria[name]['check'])}. "
                "Look at text/deliverables/ for what the check sees."
            )
    facts = {name: each["weight"] for name, each in criteria.items() if each["weight"] > 0}
    free = [name for name in facts if copied[name]]
    if sum(facts[name] for name in free) > sum(facts.values()) / 2:
        yield (
            f"{RUBRIC}: the reference documents already have {', '.join(free)}. At most half of the points for facts "
            "that code can look up may be there to copy; ask for more that has to be worked out."
        )


@check
def nothing_is_given_away(ws: Workspace):
    request = ws.read(REQUEST)
    for each in ws.json(RUBRIC)["criteria"]:
        number = abs(each.get("check", {}).get("number", 0))  # A loss is often written without a sign.
        # A small whole number, such as 3, may be in the request for another reason.
        if (number >= 100 or number % 1) and re.search(rf"(?<![\d,.])({_written(number)})(?!\d)", request):
            yield f"{REQUEST} says {number:,}, which {each['id']} expects as a result"
    references = " ".join(" ".join(ws.read(name).split()) for name in ws.files("text/references/"))
    for name in ws.files("text/deliverables/"):
        for line in ws.read(name).splitlines():
            line = " ".join(line.split())
            is_text = " | " not in line  # A workbook may well take over the rows that it works with.
            if is_text and len(line) >= 120 and line in references:
                yield f"{PurePosixPath(name).stem} has a passage word for word from a reference document: {line[:80]!r}"


def _written(number: float) -> str:
    forms = (f"{number:,.0f}", f"{number:.0f}") if number % 1 == 0 else (f"{number:,.1f}", f"{number:,.2f}")
    return "|".join(re.escape(form) for form in forms)
