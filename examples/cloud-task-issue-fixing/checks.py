"""The checks that hold the author and the steward, and the decision that ends or continues the rounds."""

import hashlib
import re
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from minicomb import Agent, Check, Rubric, Workspace, check, json_matches, verify
from minicomb.harbor import noop_fails, oracle_passes, solution_fails, valid

EMULATORS = Path(__file__).parent / "emulators"
TASK_FORMAT = "1.4"
"""The version of Harbor's task format that every task has."""


@dataclass(frozen=True)
class Policy:
    """The rule a task ships by. The solver's values repeat `[agent.solver]`, which a pipeline cannot read."""

    emulator: str
    max_rounds: int
    trials: int
    pass_ceiling: int
    replacements: int
    solver_model: str
    solver_agent: str
    solver_effort: str
    solver_timeout_s: int

    def __post_init__(self) -> None:
        known = sorted(path.parent.name for path in EMULATORS.glob("*/environment.md"))
        if self.emulator not in known:
            raise ValueError(f"emulator must be one of {', '.join(known)}, not {self.emulator}")
        if self.max_rounds < 1 or self.trials < 1 or self.replacements < 0 or self.solver_timeout_s < 1:
            raise ValueError("max_rounds, trials and solver_timeout_s must be at least 1, and replacements at least 0")
        if not 0 <= self.pass_ceiling < self.trials:
            raise ValueError(f"pass_ceiling must be from 0 to {self.trials - 1}, below the number of trials")


# The gate, which the author and every revision pass

_FAIL_FAST = re.compile(r"(?<![-\w])(-x|--exitfirst|--maxfail)(?![-\w])")


def gate(policy: Policy) -> list:
    """Cheapest first. The three trials run at the same time, and all their problems come back together."""
    return [
        valid.at("task"),
        hygiene.bind(timeout_s=policy.solver_timeout_s, emulator=policy.emulator),
        (oracle_passes.at("task"), noop_fails.at("task"), solution_fails("notes/shortcut", task="task")),
    ]


@check
def hygiene(ws: Workspace, timeout_s: int, emulator: str) -> Iterator[str]:
    """What can be told about the task without running it."""
    venue = EMULATORS / emulator / "venue/environment"
    for path in sorted(path for path in venue.rglob("*") if path.is_file()):
        name = path.relative_to(venue).as_posix()
        if not ws.exists(f"task/environment/{name}") or ws.read_bytes(f"task/environment/{name}") != path.read_bytes():
            yield (
                f"task/environment/{name} must be venue/environment/{name} byte for byte; copy it unchanged, since "
                "every task of the run shares the venue the oracle has proven"
            )

    try:
        config = tomllib.loads(ws.read("task/task.toml"))
    except tomllib.TOMLDecodeError as error:
        yield f"task/task.toml: {error}"
        return
    if (version := config.get("schema_version")) != TASK_FORMAT:
        yield f"task/task.toml: schema_version must be {TASK_FORMAT!r}, the format of environment.md; found {version!r}"
    name = _table(config, "task").get("name")
    if not isinstance(name, str) or not name.strip():
        yield (
            "task/task.toml: [task] name must be a non-empty org/name string; it is the delivered record's task slug"
        )
    if (kind := _table(config, "metadata").get("task_type")) != "issue_fixing":
        yield f"task/task.toml: [metadata] task_type must be 'issue_fixing'; found {kind!r}"
    limit = _table(config, "agent").get("timeout_sec")
    if isinstance(limit, bool) or limit != timeout_s:
        yield (
            f"task/task.toml: [agent] timeout_sec must be {timeout_s}, the solver budget of this run; found {limit!r}"
        )
    exports = config.get("artifacts")
    sources = [_source(entry).rstrip("/") for entry in exports] if isinstance(exports, list) else []
    if "/app" not in sources:
        yield (
            'task/task.toml: artifacts must export the solver\'s working tree (artifacts = ["/app"]); the pipeline '
            "keeps it as that trial's submission"
        )

    test = _text(ws, "task/tests/test.sh")
    if "reward.txt" not in test:
        yield (
            "task/tests/test.sh: the verifier must name reward.txt and write it on every path, or a failed run is "
            "graded as an infrastructure error"
        )
    if found := sorted(set(_FAIL_FAST.findall(test))):
        yield (
            f"task/tests/test.sh: {', '.join(found)} stops the verifier at the first failure; every group must run so "
            "the steward sees what else held"
        )
    if compiled := ws.files("task/**/__pycache__/**", "task/**/*.pyc"):
        yield f"{', '.join(compiled[:5])}: compiled Python must not ship inside the task"
    dockerfile = _text(ws, "task/environment/Dockerfile")
    if named := [word for word in ("solution", "tests", "notes") if re.search(rf"\b{word}\b", dockerfile)]:
        yield (
            f"task/environment/Dockerfile references {', '.join(named)}; the image build context must not reach the "
            "reference, the verifier or the design notes"
        )
    for required in ("notes/DIFFICULTY.md", "notes/journal.md"):
        if not _text(ws, required).strip():
            yield f"{required} must not be empty"
    if not ws.exists("notes/shortcut/solve.sh"):
        yield "notes/shortcut/solve.sh is required: the shortcut is the one control the oracle executes"


def _table(config: dict, name: str) -> dict:
    value = config.get(name)
    return value if isinstance(value, dict) else {}


def _source(entry: object) -> str:
    return str(entry.get("source") or "") if isinstance(entry, dict) else str(entry)


def _text(ws: Workspace, name: str) -> str:
    return ws.read_bytes(name).decode(errors="replace") if ws.exists(name) else ""


# The steward's verdict, and what follows from it


@check
def judges_every_failure(ws: Workspace, probe: dict, journal_before: str) -> list[str]:
    """`verdict.json` judges each failed valid trial once, and the journal grew."""
    problems = verdict_problems(ws.json("verdict.json"), failed_trials(probe))
    if len(_text(ws, "notes/journal.md").strip()) <= len(journal_before.strip()):
        problems.append("notes/journal.md must gain this sitting's entry; the next sitting has only your files")
    return problems


def failed_trials(probe: dict) -> list[str]:
    return [row["trial"] for row in probe["trials"] if row["valid"] and (row["reward"] or 0) < 1]


def verdict_problems(verdict: object, expected: list[str]) -> list[str]:
    if not isinstance(verdict, dict):
        return ["verdict.json must be a JSON object"]
    problems = []
    if not _is_text(verdict.get("summary")):
        problems.append("verdict.json: summary must be a non-empty string")
    failures = verdict.get("failures")
    if not isinstance(failures, list):
        problems.append("verdict.json: failures must be a list with one entry per failed trial")
        failures = []
    named = [row.get("trial") for row in failures if isinstance(row, dict)]
    if missing := [trial for trial in expected if trial not in named]:
        problems.append(f"verdict.json: failures must judge every failed trial; missing {', '.join(missing)}")
    if extra := sorted({str(trial) for trial in named if trial not in expected or named.count(trial) > 1}):
        problems.append(
            f"verdict.json: failures name {', '.join(extra)}, which is not a failed trial of this round or is named "
            f"twice; the failed trials are {', '.join(expected) or 'none'}"
        )
    for row in failures:
        if not isinstance(row, dict) or row.get("attribution") not in ("work", "task"):
            label = row.get("trial") if isinstance(row, dict) else row
            problems.append(f"verdict.json: {label}: attribution must be one of work, task")
            continue
        label = row.get("trial")
        if not _is_text(row.get("summary")):
            problems.append(f"verdict.json: {label}: summary must say what failed and why")
        if row["attribution"] == "work" and not _is_text(row.get("where_findable")):
            problems.append(
                f"verdict.json: {label}: a failure that is the solver's work names where_findable, where a careful "
                "engineer would have learned the requirement"
            )
    return problems


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


@dataclass(frozen=True)
class Decision:
    status: str
    """`accepted`, `revising`, `failed_difficulty`, `failed_validation_incomplete` or `failed_p0`."""
    stop: bool
    reason: str


def decide(probe: dict, verdict: dict | None, number: int, policy: Policy) -> Decision:
    """Whether round `number` ships its task, asks for a revision, or ends the task as failed."""
    where = (
        f"round {number} of {policy.max_rounds}: {probe['passes']} of {probe['valid']} valid trials passed, the "
        f"ceiling is {policy.pass_ceiling}"
    )
    if probe["valid"] != policy.trials:
        reason = f"{where}; {policy.trials} valid trials are needed and no rerun remains"
        return Decision("failed_validation_incomplete", True, reason)
    if verdict is None:
        reason = f"{where}; the steward's sitting never left a verdict that passed its checks"
        return Decision("failed_validation_incomplete", True, reason)
    faults = blamed(verdict)
    if probe["passes"] <= policy.pass_ceiling and not faults:
        reason = f"{where}, and the steward attributes every failure to the solver's work"
        return Decision("accepted", True, reason)
    if number < policy.max_rounds:
        why = f"{len(faults)} failure(s) are the task's" if faults else "too many trials passed"
        return Decision("revising", False, f"{where}; {why}")
    if faults:
        named = "; ".join(f"{row.get('trial')}: {row.get('summary')}" for row in faults)
        reason = f"{where}; no round remains and failure(s) are still the task's: {named}"
        return Decision("failed_p0", True, reason)
    return Decision("failed_difficulty", True, f"{where}; no round remains")


def blamed(verdict: dict) -> list[dict]:
    """The failures that the steward calls the task's fault."""
    return [row for row in verdict["failures"] if row["attribution"] == "task"]


@check
async def revision_passes_gate(ws: Workspace, probe: dict, number: int, policy: Policy) -> tuple[str, ...]:
    """The author's gate, but only when the verdict sends the task to another round."""
    if decide(probe, ws.json("verdict.json"), number, policy).stop:
        return ()
    return tuple((await verify(ws, gate(policy))).problems)


# In early runs, revisions made a task fair by explaining it: one ticket grew from three symptoms to thirteen, most of
# them with the way to repair them.
wording = Rubric(
    Agent("editor"),
    {
        "no_giveaway": (
            "`before/` and `after/` hold what the solver of a task may read, before and after a revision. Judge only "
            "what `after/` adds or changes. It is written like an operator's ticket: it says what somebody can see go "
            "wrong, what has to hold, or how to run things. Exact times, error codes and required outcomes are fine, "
            "and so are faults of the local emulator and how to live with them. It does not name the cause inside the "
            "program, the code or the mechanism to change, or a step of the repair."
        )
    },
    name="wording",
    instruction="If the revision adds nothing, it meets the criterion. For a passage that does not, say what to cut.",
)


@check
async def revision_gives_nothing_away(ws: Workspace, probe: dict, number: int, policy: Policy) -> tuple[str, ...]:
    """What the revision adds to the instruction and to the documents beside the program is no diagnosis."""
    if decide(probe, ws.json("verdict.json"), number, policy).stop:
        return ()
    probed = f"history/round-{number}/task"
    shown = ws.files("task/instruction.md", "task/environment/**/*.md")
    changed = [
        name
        for name in (name.removeprefix("task/") for name in shown)
        if not ws.exists(f"{probed}/{name}") or ws.read_bytes(f"{probed}/{name}") != ws.read_bytes(f"task/{name}")
    ]
    if not changed:
        return ()
    for name in changed:
        ws.copy(f"task/{name}", f"wording/after/{name}")
        ws.write(f"wording/before/{name}", ws.read_bytes(f"{probed}/{name}") if ws.exists(f"{probed}/{name}") else "")
    return tuple((await verify(ws, [wording.at("wording")])).problems)


# The delivery


def checksum(hashes: dict[str, str]) -> str:
    """One hash for a whole task, from the hash of each file."""
    return hashlib.sha256("".join(f"{name}\0{hashes[name]}\n" for name in sorted(hashes)).encode()).hexdigest()


_STATUSES = ["accepted", "failed_difficulty", "failed_validation_incomplete", "failed_p0"]
_RECORD = {
    "schema_version": {"enum": ["issue-fixing-record-v1"]},
    "source_slug": {"type": "string", "minLength": 2},
    "source": {
        "type": "object",
        "additionalProperties": False,
        "required": ["title", "canonical_url"],
        "properties": {
            "title": {"type": "string", "minLength": 5},
            "canonical_url": {"type": "string", "minLength": 10},
        },
    },
    "task_slug": {"type": "string", "minLength": 2},
    "task_type": {"enum": ["issue_fixing"]},
    "status": {"enum": _STATUSES},
    "reason": {"type": "string", "minLength": 5},
    "rounds": {"type": "array", "minItems": 1, "items": {"type": "object"}},
    "policy": {"type": "object"},
    "task_checksum": {"type": "string", "minLength": 64},
    "hashes": {"type": "object"},
    "created_at": {"type": "string", "minLength": 20},
}
RECORD_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": list(_RECORD),
    "properties": _RECORD,
}


@check
def task_intact(ws: Workspace) -> Iterator[str]:
    """`record.json` hashes exactly the task that is delivered."""
    if ws.json("record.json")["hashes"] != ws.at("task").hashes():
        yield "record.json does not hash the task that is delivered"


def delivery() -> list[Check]:
    return [json_matches("record.json", RECORD_SCHEMA), task_intact]
