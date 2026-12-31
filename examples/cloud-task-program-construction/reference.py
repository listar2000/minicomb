"""Checks of the preparation: does the plan make sense, does the program build, and does it work in the venue?"""

import hashlib
import re
import subprocess
from collections.abc import Iterator, Sequence
from pathlib import Path

import venue

from minicomb import Agent, Rubric, Workspace, check, open_sandbox
from minicomb.harbor import Trials, solve

PROFILE = "native-elf-floci"
BUILD_LIMIT_S = 3600
PROBE_LIMIT_S = 180
RECIPES = ["dependencies.sh", "build.sh", "runtime.sh", "probe.sh"]
BUILT_FROM = ["seed.json", "provenance.json", "tools/", "preparation/dependencies.sh", "preparation/build.sh"]

_BASE = """\
FROM python:3.12-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends build-essential ca-certificates curl git pkg-config && rm -rf /var/lib/apt/lists/*
RUN groupadd -g 2000 candidate && useradd -u 2000 -g 2000 -m candidate
WORKDIR /work
"""

_BUILD_IMAGE = f"""{_BASE}\
COPY seed.json provenance.json tools/ /upstream/
RUN python /upstream/source_workspace.py /upstream /scratch && mv /scratch/source /source && mkdir -p /scratch/release && mv /scratch/release /release && rm -rf /scratch
COPY preparation/dependencies.sh /recipes/
RUN mkdir -p /preparation-status && (bash /recipes/dependencies.sh > /preparation-status/dependencies.log 2>&1; echo $? > /preparation-status/dependencies.status)
COPY preparation/build.sh /recipes/
"""
"""A recipe that fails still gives an image, so its log can be shown to the agent."""

_PROBE_IMAGE = f"""{_BASE}\
ENV AWS_ENDPOINT_URL=http://engines:4566 AWS_DEFAULT_REGION=us-east-1 AWS_REGION=us-east-1 AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test AWS_EC2_METADATA_DISABLED=true
RUN apt-get update && apt-get install -y --no-install-recommends iproute2 procps && rm -rf /var/lib/apt/lists/* && pip install --no-cache-dir boto3==1.35.99
COPY floci_venue.py /usr/local/bin/floci-venue
COPY recipes/runtime.sh /runtime.sh
RUN mkdir -p /preparation-status && (bash /runtime.sh > /preparation-status/runtime.log 2>&1; echo $? > /preparation-status/runtime.status)
COPY reference/ /reference/
COPY recipes/probe.sh /probe.sh
RUN chmod 755 /usr/local/bin/floci-venue /probe.sh && chmod -R a+rX /reference && chmod 111 /reference/program && mkdir -p /work && chown candidate:candidate /work
"""

_PROBE_TEST = f"""\
#!/bin/bash
set -uo pipefail
mkdir -p /logs/verifier
cp /preparation-status/runtime.log /logs/verifier/runtime.log
status=$(cat /preparation-status/runtime.status)
if [ "$status" != 0 ]; then
  echo "runtime.sh exited $status" > /logs/verifier/command-status.txt
  echo 0 > /logs/verifier/reward.txt
  exit 0
fi
floci-venue up > /logs/verifier/venue.log 2>&1 || exit 1
cd /work
timeout {PROBE_LIMIT_S} runuser -u candidate -- bash /probe.sh /reference </dev/null > /logs/verifier/probe.log 2>&1
status=$?
echo "$status" > /logs/verifier/command-status.txt
if [ "$status" = 0 ]; then echo 1; else echo 0; fi > /logs/verifier/reward.txt
"""


def _probe_settings(engines: list[str]) -> str:
    machine = venue.machine(engines)
    return f"""\
schema_version = "1.4"
[task]
name = "program-construction/reference-preparation"
[agent]
user = "root"
network_mode = "no-network"
[environment]
network_mode = "public"
cpus = {machine["cpus"]}
memory_mb = {machine["memory_mb"]}
build_timeout_sec = 2400
[environment.healthcheck]
command = "floci-venue up"
timeout_sec = 400.0
retries = 4
[verifier]
user = "root"
network_mode = "no-network"
timeout_sec = 2400
"""


@check
def plan_is_sound(ws) -> Iterator[str]:
    plan = ws.json("preparation.json")
    if not isinstance(plan, dict):
        yield "preparation.json has to be an object"
        return
    if plan.get("profile") != PROFILE or plan.get("build_mode") not in ("release", "source"):
        yield f"preparation.json: declare profile={PROFILE} and build_mode=release|source"
    if problem := venue.engine_problem(plan.get("engines")):
        yield problem
    if plan.get("build_mode") == "release" and not ws.json("seed.json").get("binary_sha256"):
        yield (
            "preparation.json: this seed has no verified release binary. "
            "A recipe that compiles the pinned source has to declare build_mode=source"
        )
    if plan.get("decision") not in ("ready", "unsupported"):
        yield "preparation.json: decision has to be ready, or unsupported with a concrete reason"
    if plan.get("decision") == "unsupported" and not plan.get("reason"):
        yield "preparation.json: unsupported requires specific evidence and a reason"


@check
def recipes_parse(ws) -> Iterator[str]:
    if ws.json("preparation.json")["decision"] == "unsupported":
        return
    for name in RECIPES:
        script = ws.read_bytes(f"preparation/{name}")
        parsed = subprocess.run(["bash", "-n"], input=script, capture_output=True, timeout=10)
        if parsed.returncode:
            yield f"preparation/{name}: {parsed.stderr.decode(errors='replace').strip()}"


@check(writes=["preparation-runs/", "preparation-evidence.json", "reference/", "built-from.json"])
async def reference_runs(ws: Workspace) -> list[str]:
    """Build the program from its recipes, then probe it in the venue without its source.

    What this keeps is the evidence for the agent and the judge, and the program itself in `reference/`.
    """
    plan = await ws.json("preparation.json")
    evidence = {"decision": plan["decision"], "evidence_root": None}
    problems = []
    if plan["decision"] == "ready":
        run = f"preparation-runs/{len({name.split('/')[1] for name in await ws.files('preparation-runs/')}) + 1}"
        evidence["evidence_root"] = run
        engines = plan.get("engines") or []
        problems = await _build(ws, plan, f"{run}/build") or await _probe(ws, engines, f"{run}/probe")
    await ws.write_json("preparation-evidence.json", evidence)
    return problems


async def _build(ws: Workspace, plan: dict, logs: str) -> list[str]:
    """Make `reference/`, and note in `built-from.json` what it was built from. A build can take an hour, so it is done
    again only when one of these files has changed."""
    built_from, seed = await ws.hashes(*BUILT_FROM), await ws.json("seed.json")
    if await ws.exists("built-from.json") and await ws.json("built-from.json") == built_from:
        return list(program_problems(await ws.fetch("reference/") / "reference", plan, seed))

    here = await ws.fetch(*BUILT_FROM)
    (here / "Dockerfile").write_text(_BUILD_IMAGE)
    size = venue.machine(plan.get("engines") or [])
    async with open_sandbox("build", build=here, network=False, cpus=size["cpus"], memory_mb=size["memory_mb"]) as box:
        result = await box.exec(_RUN_BUILD)
        await box.download("/preparation-status", here / "logs")
        if result.exit_code == 0:
            await box.download("/payload", here / "reference")
    await ws.copy(here / "logs", logs)
    if result.exit_code:
        what = (
            f"Reference build exceeded its {BUILD_LIMIT_S} s budget (exit 124); lighten the build or fix the hang "
            "using these native diagnostics."
            if result.exit_code == 124
            else "Reference build recipe failed; repair the recipe using these native diagnostics."
        )
        return [explained(what, here / "logs", logs, ["command-status.txt", "build.log", "dependencies.log"])]
    problems = list(program_problems(here / "reference", plan, seed))
    if not problems:
        await ws.copy(here / "reference")
        await ws.write_json("built-from.json", built_from)
    return problems


_RUN_BUILD = f"""\
status=$(cat /preparation-status/dependencies.status)
if [ "$status" != 0 ]; then
  echo "dependencies.sh exited $status" > /preparation-status/command-status.txt
  exit 1
fi
mkdir -p /payload && cd /source
timeout {BUILD_LIMIT_S} bash /recipes/build.sh /payload </dev/null > /preparation-status/build.log 2>&1
status=$?
echo "$status" > /preparation-status/command-status.txt
exit "$status"
"""


def program_problems(folder: Path, plan: dict, seed: dict) -> Iterator[str]:
    """What is wrong with what `build.sh` made. The solver may run one file but not read it, so there is only that one
    executable."""
    program = folder / "program"
    for path in sorted(folder.rglob("*")):
        name = path.relative_to(folder).as_posix()
        if path.is_symlink():
            yield f"{name}: payload must materialize links and special files"
        elif path.is_file() and path != program:
            with path.open("rb") as file:
                start = file.read(4)
            if path.stat().st_mode & 0o111 or start.startswith((b"\x7fELF", b"#!")) or ".so" in path.suffixes:
                yield (
                    f"{name}: this profile admits one protected ELF plus data assets; executable helpers/private "
                    "libraries need another profile"
                )
    if not program.is_file() or not program.read_bytes().startswith(b"\x7fELF"):
        yield f"{PROFILE} requires an ELF program"
    elif plan["build_mode"] == "release" and _sha256(program) != seed.get("binary_sha256"):
        yield "Release recipe changed the verified upstream executable."


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def _probe(ws: Workspace, engines: list[str], logs: str) -> list[str]:
    """The venue is several containers, so the probe is a small Harbor task, whose own solution does nothing."""
    task = {
        "task.toml": _probe_settings(engines),
        "instruction.md": "Trusted reference preparation; no solver.\n",
        "solution/solve.sh": "#!/bin/sh\n",
        "tests/test.sh": _PROBE_TEST,
        "environment/Dockerfile": _PROBE_IMAGE,
        **{f"environment/{name}": content for name, content in venue.files(engines).items()},
    }
    for name, content in task.items():
        await ws.write(f"probe/{name}", content)
    await ws.copy("reference", "probe/environment/reference")
    await ws.copy("preparation", "probe/environment/recipes")

    trials = await solve(ws.at("probe"), None, times=1, replacements=2)
    return await keep_probe_logs(ws, trials, logs)


async def keep_probe_logs(ws: Workspace, trials: Trials, logs: str) -> list[str]:
    """Only the last trial got a reward. Keep its logs and tell the preparer what failed."""
    folder = await trials.logs.at(trials.trials[-1].folder.name).fetch()
    await ws.copy(folder, logs)
    if trials.passes:
        return []
    status = folder / "verifier/command-status.txt"
    if status.exists() and status.read_text().strip() == "124":
        what = (
            f"Reference probe exceeded its {PROBE_LIMIT_S} s budget (exit 124); shorten the probe or fix the hang "
            "using these native diagnostics."
        )
    else:
        what = (
            "Source-free candidate-user probe in the Floci venue failed; repair runtime closure/probe using these "
            "native diagnostics."
        )
    names = ["command-status.txt", "probe.log", "runtime.log", "venue.log"]
    return [explained(what, folder / "verifier", f"{logs}/verifier", names)]


def explained(what: str, folder: Path, logs: str, names: Sequence[str], limit: int = 6000) -> str:
    """A failed build or probe for the agent that has to repair it, with excerpts of the logs in `folder`, which it finds
    at `logs`."""
    text = (
        f"{what}\nRetained artifact path: {logs}\n"
        "Read the full failing log before editing. Diagnose the first causal error, make the smallest recipe/check "
        "repair, and record the cause and change in preparation.json. Do not suppress a failing command or relax "
        "behavioral equivalence or payload checks to obtain a pass.\n"
    )
    for name in names:
        content = (folder / name).read_text(errors="replace") if (folder / name).exists() else ""
        if not content.strip():
            continue
        long = name in ("build.log", "probe.log")
        section = f"\n--- {logs}/{name} ---\n{excerpt(content, 4000 if long else 1000)}\n"
        if len(section) > limit - len(text):
            return text + section[: max(0, limit - len(text) - 32)] + "\n[feedback excerpt limit reached]"
        text += section
    return text


def excerpt(text: str, limit: int) -> str:
    """The start, the lines around errors, and the end of a long log."""
    if len(text) <= limit:
        return text
    lines = text.splitlines()
    wrong = re.compile(r"error|fatal|failed|mismatch|traceback|not found|permission denied", re.IGNORECASE)
    hits = [number for number, line in enumerate(lines) if wrong.search(line)]
    shown = {n for hit in hits[:3] + hits[-3:] for n in range(max(0, hit - 2), min(len(lines), hit + 4))}
    context = "\n".join(f"{number + 1}: {lines[number]}" for number in sorted(shown))
    head, tail = min(500, limit // 5), min(1000, limit // 3)
    return (
        f"{text[:head]}\n[diagnostic lines]\n{context[: limit - head - tail - 100]}\n"
        f"[log tail; full log retained]\n{text[-tail:]}"
    )


ready = Rubric(
    Agent("judge"),
    {
        "faithful_reference": (
            "The recipe builds the actual pinned upstream application, a faithful thin adapter to its natural public API, or copies its verified release. "
            "No substitute implementation, invented interface, semantic patch, source in public assets, or builder path dependency. "
            "Runtime closure, the declared engines and a concise preparation.json handoff with working invocation, endpoint setup, native findings "
            "and source/test pointers are explicit. Unsupported decisions identify a concrete native-ELF profile or Floci venue incompatibility, "
            "not inconvenience, a mismatched seed description or a transient failure."
        ),
        "substantive_preview": (
            "For ready references, the retained source-free probe exercises successful public operations against the Floci venue and checks their "
            "AWS and engine data effects, not merely help or errors. Public interface documentation describes invocation, endpoint setup and "
            "discoverable scope without leaking source or exact hidden-case answers. Unsupported references need concrete evidence, not successful probes."
        ),
    },
    name="reference_readiness",
    instruction=(
        "Start with preparation.json and its handoff, then the recipes and public-docs. Follow its source/test pointers as needed; tools/source_workspace.py "
        "rehydrates the pinned tree in /tmp if a concrete source check needs it. Check actual native trial logs named by the evidence. This is a read-only "
        "review: do not edit the artifact or repeat a successful probe merely to reproduce trusted execution. Reject all concrete material defects together. "
        "Do not demand an unrelated task or difficulty hardening."
    ),
)
