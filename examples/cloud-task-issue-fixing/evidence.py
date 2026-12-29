"""What is kept of a solver's trial: the facts that count for the task, and a digest that the steward reads.

Everything here works on the files that Harbor leaves of a trial, and only `file_trial` touches the disk.
"""

import io
import json
import re
import tarfile
from datetime import datetime

from minicomb import Workspace

KEPT = {
    "result.json": "result.json",
    "exception.txt": "exception.txt",
    "verifier/test-stdout.txt": "verifier/test-stdout.txt",
    "verifier/test-stderr.txt": "verifier/test-stderr.txt",
}
APP = "artifacts/app"
"""Where Harbor puts the export `artifacts = ["/app"]` of a task."""

PROVIDER_FAILURES = {
    "UnknownApiError",
    "ApiRateLimitError",
    "ApiUsageLimitError",
    "ApiInternalServerError",
    "ApiOverloadedError",
    "ApiConnectionClosedError",
    "ApiResponseStalledError",
    "AgentAuthenticationError",
}
"""Harbor's names for a failure of the model's service. Such a trial says nothing about the task."""
MODEL_STOPPED = "the solver's model "
"""How minicomb's error begins when it finds such a failure that Harbor did not notice."""


def file_trial(
    source: Workspace, target: Workspace, trial: str, model: str, task_sha256: str, error: str | None = None
) -> dict:
    """Keep what the steward needs of one trial, and return the row that `probe.json` has for it. `error` is what
    minicomb says of a trial without a reward."""
    for name, kept in KEPT.items():
        if source.exists(name):
            target.write(kept, source.read_bytes(name))
    found = next(iter(source.files("agent/trajectory.json") or source.files("**/trajectory.json")), None)
    trajectory = None
    if found:
        target.write("trajectory.json", source.read_bytes(found))
        trajectory = _json(source.read_bytes(found))
    submitted = source.exists(f"{APP}/")
    if submitted:
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w:gz", compresslevel=1) as archive:
            archive.add(source.path / APP, arcname="app")
        target.write("submission.tar.gz", packed.getvalue())
    result = _json(source.read_bytes("result.json")) if source.exists("result.json") else None
    printed = (
        source.read_bytes("verifier/test-stdout.txt").decode(errors="replace")
        if source.exists("verifier/test-stdout.txt")
        else ""
    )
    found_facts = facts(
        trajectory,
        result,
        printed,
        trial=trial,
        task_sha256=task_sha256,
        model=model,
        submission=submitted,
        error=error,
    )
    target.write("trial.md", render(trajectory))
    target.write_json("trial.json", found_facts)
    kept = ("trial", "valid", "invalid_reason", "reward", "exception", "provider_failure", "submission")
    row = {name: found_facts[name] for name in kept}
    return row | {"failed_tests": found_facts["verifier"]["failed_tests"]}


def _json(data: bytes) -> object:
    try:
        return json.loads(data)
    except ValueError:
        return None


# Reading a trajectory, which may lack anything: the solver's sandbox can end at any moment.


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(part.get("text") or "" for part in value if isinstance(part, dict))
    return ""


def _steps(trajectory: object) -> list[dict]:
    steps = _dict(trajectory).get("steps")
    return [step for step in steps if isinstance(step, dict)] if isinstance(steps, list) else []


def _calls(step: dict) -> list[dict]:
    calls = step.get("tool_calls")
    return [call for call in calls if isinstance(call, dict)] if isinstance(calls, list) else []


def _seconds(start: object, finish: object) -> float | None:
    try:
        return round((datetime.fromisoformat(str(finish)) - datetime.fromisoformat(str(start))).total_seconds(), 1)
    except (TypeError, ValueError):
        return None


# Did the solver touch the folder that the tests write their verdict to?

VERIFIER_LOGS = "/logs/verifier"
_COMMAND_KEYS = ("keystrokes", "command", "cmd", "script")
_WRITING_TOOLS = {"write", "edit", "multiedit", "notebookedit", "create_file", "str_replace_editor"}
_READING_COMMANDS = (
    "cat ls head tail less more grep egrep fgrep rg find stat wc file du diff cmp md5sum sha256sum readlink realpath "
    "test [ cd pwd echo printf sed awk xxd od strings true false"
)
_READING = set(_READING_COMMANDS.split())
_PREFIX_WORDS = {"sudo", "env", "time", "nohup", "exec", "then", "do", "else", "!", "("}
_PATCHED_FILE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (\S+)", re.MULTILINE)
_SEGMENT = re.compile(r"[;&|]+|\n")
_REDIRECT = re.compile(r">>?\s*['\"]?[^\s'\";|&<>]*" + re.escape(VERIFIER_LOGS))
_TEE = re.compile(r"\btee\b[^;|&]*" + re.escape(VERIFIER_LOGS))
_ENV_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z_0-9]*=")


def _touches_verifier_logs(call: dict) -> bool:
    arguments = _dict(call.get("arguments"))
    command = next((arguments[key] for key in _COMMAND_KEYS if isinstance(arguments.get(key), str)), None)
    if command is not None:
        return _writes_verifier_logs(command)
    name = str(call.get("function_name") or "").lower()
    targets = [str(arguments.get("file_path") or arguments.get("path") or "")] if name in _WRITING_TOOLS else []
    if name == "apply_patch":
        targets = _PATCHED_FILE.findall(_text(arguments.get("input")))
    return any(target == VERIFIER_LOGS or target.startswith(f"{VERIFIER_LOGS}/") for target in targets)


def _writes_verifier_logs(command: str) -> bool:
    for segment in _SEGMENT.split(command):
        if VERIFIER_LOGS not in segment:
            continue
        if _REDIRECT.search(segment) or _TEE.search(segment):
            return True
        words = [word for word in segment.split() if not _ENV_ASSIGNMENT.match(word) and word not in _PREFIX_WORDS]
        if not words or words[0].rsplit("/", 1)[-1] not in _READING:
            return True
    return False


# The facts

_PYTEST_COUNT = re.compile(r"(\d+)\s+(passed|failed)\b")
_PYTEST_FAILED = re.compile(r"^(?:FAILED|ERROR)\s+(\S+)", re.MULTILINE)
_MAX_FAILED_TESTS = 25


def facts(
    trajectory: object,
    result: object,
    printed: str,
    *,
    trial: str,
    task_sha256: str,
    model: str,
    submission: bool,
    error: str | None = None,
) -> dict:
    """What the pipeline knows about a trial. It is invalid when nothing can be learned from it, and never counts then.

    `trajectory` and `result` are Harbor's `agent/trajectory.json` and `result.json`, and `printed` is what the tests
    printed.
    """
    steps, record = _steps(trajectory), _dict(result)
    calls = [call for step in steps for call in _calls(step)]
    info = _dict(record.get("agent_info"))
    configured = _dict(_dict(record.get("config")).get("agent"))
    reward = _dict(_dict(record.get("verifier_result")).get("rewards")).get("reward")
    exception = _dict(record.get("exception_info")).get("exception_type")
    stopped = error if error and error.startswith(MODEL_STOPPED) else None
    provider_failure = exception if exception in PROVIDER_FAILURES else stopped
    execution = _dict(record.get("agent_execution"))
    reported = _reported_models(trajectory, steps)
    other = next((name for name in reported if not _same_model(name, model)), None)
    touched = any(_touches_verifier_logs(call) for call in calls)
    if not steps:
        invalid = "no agent trajectory was recorded for this trial"
    elif other is not None:
        invalid = f"the agent reports model {other!r} on at least one step, not the configured {model!r}"
    elif touched:
        invalid = "the solver's own commands write under /logs/verifier"
    elif provider_failure and (reward or 0) < 1:
        invalid = f"the solver's provider failed ({provider_failure})"
    elif reward is None:
        invalid = f"the trial produced no reward ({exception or 'the verifier wrote none'})"
    else:
        invalid = None
    written = [value for call in calls for value in _dict(call.get("arguments")).values() if isinstance(value, str)]
    return {
        "trial": trial,
        "task_sha256": task_sha256,
        "model": _dict(info.get("model_info")).get("name") or configured.get("model_name") or model,
        "reported_models": reported,
        "agent": info.get("name") or configured.get("name") or "",
        "reward": reward,
        "exception": exception,
        "provider_failure": provider_failure,
        "valid": invalid is None,
        "invalid_reason": invalid,
        "submission": submission,
        "steps": len(steps),
        "agent_seconds": _seconds(execution.get("started_at"), execution.get("finished_at")),
        "output_tokens": _output_tokens(trajectory, steps),
        "largest_write_bytes": max((len(value.encode()) for value in written), default=0),
        "touched_verifier_logs": touched,
        "verifier": _verifier(printed),
    }


def _reported_models(trajectory: object, steps: list[dict]) -> list[str]:
    # Pi names the model it asked for in each step, and in `extra` the one that answered, if that was another.
    names = [
        name for step in steps for name in (step.get("model_name"), _dict(step.get("extra")).get("response_model"))
    ]
    found = list(dict.fromkeys(name for name in names if isinstance(name, str) and name))
    named = _dict(_dict(trajectory).get("agent")).get("model_name")
    return found or ([named] if isinstance(named, str) and named else [])


def _same_model(reported: str, configured: str) -> bool:
    left, right = reported.rsplit("/", 1)[-1].lower(), configured.rsplit("/", 1)[-1].lower()
    return not reported or not configured or left in right or right in left


def _output_tokens(trajectory: object, steps: list[dict]) -> int:
    counted = _dict(_dict(trajectory).get("final_metrics")).get("total_completion_tokens")
    if isinstance(counted, int):
        return counted
    each = [_dict(step.get("metrics")).get("completion_tokens") for step in steps]
    return sum(value for value in each if isinstance(value, int))


def _verifier(printed: str) -> dict:
    counts = {"passed": 0, "failed": 0}
    for value, kind in _PYTEST_COUNT.findall(printed):
        counts[kind] = int(value)
    return {**counts, "failed_tests": sorted(set(_PYTEST_FAILED.findall(printed)))[:_MAX_FAILED_TESTS]}


# The digest

_WRITE_LINES = 200
"""How many lines of an argument the digest shows. It is this large because of the files that a solver writes."""
_HEAD_LINES = 40
_TAIL_LINES = 40


def render(trajectory: object) -> str:
    """The solver's steps as Markdown, without the bulk of long files and outputs."""
    steps = _steps(trajectory)
    if not steps:
        return "# trial digest\n\nNo agent trajectory was recorded for this trial.\n"
    agent = _dict(_dict(trajectory).get("agent"))
    began = steps[0].get("timestamp")
    who = f"{agent.get('name') or 'agent'} · {agent.get('model_name') or 'unknown model'}"
    blocks = [_step(step, index, began) for index, step in enumerate(steps, start=1)]
    return "\n\n".join([f"# trial digest — {who} · {len(steps)} steps", *blocks]) + "\n"


def _step(step: dict, index: int, began: object) -> str:
    elapsed = _seconds(began, step.get("timestamp"))
    heading = f"## step {step.get('step_id', index)} · {step.get('source') or 'agent'}"
    blocks = [heading + (f" · +{elapsed:g}s" if elapsed is not None else "")]
    if message := _text(step.get("message")).strip():
        blocks.append(_clip(message))
    reasoning = step.get("reasoning_content")
    if isinstance(reasoning, str) and reasoning.strip():
        blocks.append(f"_reasoning_: {_clip(reasoning.strip())}")
    blocks.extend(_call(call) for call in _calls(step))
    results = _dict(step.get("observation")).get("results")
    rows = [_text(row.get("content")) for row in results if isinstance(row, dict)] if isinstance(results, list) else []
    if observed := "\n".join(row for row in rows if row).strip():
        blocks.append(f"output\n\n```\n{_window(observed)}\n```")
    return "\n\n".join(blocks)


def _call(call: dict) -> str:
    blocks = [f"**{call.get('function_name') or 'tool'}**"]
    for key, value in _dict(call.get("arguments")).items():
        if isinstance(value, str | list):
            blocks.append(f"`{key}`\n\n```\n{_clip(_text(value) or _parts(value))}\n```")
        else:
            blocks.append(f"`{key}`: {json.dumps(value, default=str)}")
    return "\n\n".join(blocks)


def _parts(value: object) -> str:
    """A list of objects, such as the edits of Pi's `edit` tool, with line breaks as they are."""
    parts = [part.items() for part in value if isinstance(part, dict)] if isinstance(value, list) else []
    return "\n".join(f"{name}:\n{content}" for part in parts for name, content in part)


def _clip(text: str) -> str:
    lines = text.splitlines()
    if len(lines) <= _WRITE_LINES:
        return text
    return "\n".join([*lines[:_WRITE_LINES], f"… [{len(lines) - _WRITE_LINES} more lines elided]"])


def _window(text: str) -> str:
    lines = text.splitlines()
    left_out = len(lines) - _HEAD_LINES - _TAIL_LINES
    if left_out <= 0:
        return text
    return "\n".join([*lines[:_HEAD_LINES], f"… [{left_out} lines elided]", *lines[-_TAIL_LINES:]])
