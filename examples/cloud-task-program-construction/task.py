"""The parts of the task that no agent may decide: its settings, containers, tools for grading and legal notices.

The curator writes the instruction, the guides and the tests. `scaffold` writes everything else over what is there.
"""

import hashlib
import json
from pathlib import Path

import venue
from runtime.tools.acquisition import is_attribution

from minicomb import Workspace

RUNTIME = Path(__file__).parent / "runtime"
PIPELINE = "program-construction"

FILES = {
    "environment/Dockerfile": "Dockerfile.solver",
    "environment/toolchains.py": "toolchains.py",
    "tests/Dockerfile": "Dockerfile.verifier",
    **{
        f"tests/{name}": name
        for name in (
            "test.sh",
            "build.py",
            "verify.py",
            "harness.py",
            "runtime_adapter.py",
            "fixture_io.py",
            "toolchains.py",
        )
    },
}
"""The files of every task, and their names in `runtime/task/`."""

SOLUTION = """\
#!/bin/bash
set -eu
mkdir -p /app
cp -a /solution/reference /app/reference
cat > /app/build.sh <<'BUILD'
#!/bin/sh
set -eu
cd /app
cp -a reference/. /app/
chmod 755 program
BUILD
chmod 755 /app/build.sh
"""
"""The task's own solution is the real program."""

RUNTIME_INSTRUCTION = (
    "The task image's language/toolchain versions and Python packages are recorded in "
    "/etc/task-runtime.json before agent setup. Extra runtimes or packages installed "
    "by the agent harness are not guaranteed in the verifier. Only /app transfers; build.sh "
    "and program run offline as candidate with PATH=/usr/local/bin:/usr/bin:/bin and the AWS "
    "endpoint settings of this environment. Use the task-provided tools or bundle additional "
    "dependencies under /app and select them explicitly."
)


async def scaffold(ws: Workspace) -> None:
    seed = await ws.json("seed.json")
    engines = (await ws.json("preparation.json")).get("engines") or []

    await ws.remove("task/ATTRIBUTION.md")  # Written anew below.
    for name in await notices_in(ws, "task"):
        await ws.copy(f"task/{name}", f"legal/task/{name}")
        await ws.remove(f"task/{name}")

    await ws.write("task/task.toml", settings(task_name(seed), engines))
    await ws.write("task/solution/solve.sh", SOLUTION)
    for name, source in FILES.items():
        await ws.copy(RUNTIME / "task" / source, f"task/{name}")
    for folder in ("task/environment", "task/tests"):
        await ws.copy("preparation/runtime.sh", f"{folder}/runtime-dependencies.sh")
        for name, content in venue.files(engines).items():
            await ws.write(f"{folder}/{name}", content)

    notices = {name: await ws.read_bytes(name) for name in await ws.files("legal/")}
    for source, targets in {
        "reference": ["task/environment/reference", "task/solution/reference"],
        "public-docs": ["task/environment/docs"],
    }.items():
        found = await notices_in(ws, source)
        notices |= {f"{source}/{name}": await ws.read_bytes(f"{source}/{name}") for name in found}
        for target in targets:
            await ws.copy(source, target)
            for name in found:
                await ws.remove(f"{target}/{name}")
    await ws.write("task/ATTRIBUTION.md", _attribution(seed, notices))
    await ws.remove("task/**/__pycache__/")
    await ws.remove("task/**/*.pyc")

    if await ws.exists("task/instruction.md"):
        text = await ws.read("task/instruction.md")
        if RUNTIME_INSTRUCTION not in text:
            await ws.write("task/instruction.md", f"{text.rstrip()}\n\n{RUNTIME_INSTRUCTION}\n")


async def notices_in(ws: Workspace, folder: str) -> list[str]:
    return [name for name in await ws.at(folder).files() if is_attribution(name)]


def task_name(seed: dict) -> str:
    pinned = f"{seed['repository']}@{seed['commit']}".encode()
    return (seed.get("task_name") or f"program-{hashlib.sha256(pinned).hexdigest()[:10]}").strip()


def _attribution(seed: dict, notices: dict[str, bytes]) -> bytes:
    head = (
        f"# Attribution\n\nUpstream: {seed['repository']}\nRevision: {seed['commit']}\n\n"
        "Licenses and notices for distribution only; not installed in task containers.\n"
    )
    parts = [f"## {name}\n\n```text\n".encode() + text + b"\n```\n" for name, text in notices.items()]
    return b"\n".join([head.encode(), *parts])


def settings(name: str, engines: list[str]) -> str:
    """`task.toml`. No agent and no test has a network. The machine starts with one, because the images may be built in it."""
    machine = venue.machine(engines)
    storage, build = (24576, 1800) if engines else (12288, 900)
    resources = (
        f"cpus = {machine['cpus']}\nmemory_mb = {machine['memory_mb']}\n"
        f"storage_mb = {storage}\nbuild_timeout_sec = {build}"
    )
    return f"""\
schema_version = "1.4"
artifacts = ["/app"]

[task]
name = {json.dumps(f"{PIPELINE}/{name}")}
description = "Reconstruct a pinned AWS-backed program from its documentation and executable behavior."

[metadata]
task_type = "program_construction"
category = "aws-floci"
engines = {json.dumps([engine for engine in venue.ENGINES if engine in engines])}

[agent]
user = "candidate"
network_mode = "no-network"
timeout_sec = 7200

[environment]
network_mode = "public"
{resources}

[environment.healthcheck]
command = "floci-venue up"
interval_sec = 5.0
timeout_sec = 400.0
start_period_sec = 10.0
start_interval_sec = 5.0
retries = 4

[verifier]
environment_mode = "separate"
user = "root"
network_mode = "no-network"
timeout_sec = 4800

[verifier.environment]
network_mode = "public"
{resources}
"""


def as_root(config: str) -> str:
    """The same task for a trial of its own solution, which has to install a program. The tests still run it as the
    task's user."""
    changed = config.replace('user = "candidate"', 'user = "root"')
    assert changed != config
    return changed
