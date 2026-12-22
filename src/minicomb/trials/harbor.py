"""The `harbor` trial runner: runs trials with the `harbor` command. It needs the `harbor` extra."""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import sys
import tempfile
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import harbor  # noqa: F401  # It runs as a command, but without the extra this says so before the first trial.

from minicomb.errors import SettingsError, TransientError
from minicomb.protocols import Endpoint, Trial
from minicomb.settings import AgentSettings

_KEY_VARIABLE = "MINICOMB_SOLVER_KEY"
_LABEL = "minicomb.trials"
"""The Modal tag that says which run of Harbor made a sandbox."""
_HOUR_S = 3600
_LIMIT_S = 24 * _HOUR_S
"""Harbor limits each part of a trial itself, so this only ends a Harbor that hangs."""
_CLEANUP_S = 120

# Modal's own errors, as a traceback names them, except those that say that the task asks for something wrong.
_PLATFORM_FAULT = re.compile(
    r"^[ |]*(grpclib\.exceptions|modal\.exception)\."
    r"(?!ImageBuildError|InvalidError|ExecTimeoutError|SandboxFilesystem)",
    re.MULTILINE,
)


class HarborRunner:
    def __init__(self, environment: str = "docker") -> None:
        """`environment` is where the trials run: a type of Harbor environment, such as `docker` or `modal`."""
        self._environment = environment

    async def run(
        self, task: Path, solver: AgentSettings | None, endpoint: Endpoint | None, *, times: int, out: Path
    ) -> Sequence[Trial]:
        out.mkdir(parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix="harbor-", dir=out)).resolve()
        config = _read_config(task)
        if names := _variables_read(task, config):
            error = f"the task may not read {', '.join(names)} from this machine, because it could be a key"
            return [Trial(None, folder, error)] * times

        jobs = folder / "jobs"
        environment: dict[str, Any] = {"type": self._environment}
        if self._environment == "modal":
            environment["kwargs"] = {"labels": {_LABEL: folder.name}}
        job = {
            "jobs_dir": str(jobs),
            "job_name": "job",
            "n_samples": times,
            "n_concurrent_trials": times,
            "environment": environment,
            "agents": [_agent(solver, endpoint, limited=_has_time_limit(config))],
            "tasks": [{"path": str(task.resolve())}],
        }
        (folder / "job.json").write_text(json.dumps(job, indent=2))
        # Without a key, Harbor would look for one in variables such as OPENAI_API_KEY and send it to this endpoint.
        key = (endpoint.key if endpoint else None) or "no-key-needed"
        code = -1
        try:
            code = await _run_harbor(folder / "job.json", folder / "harbor.log", key)
        finally:
            await asyncio.to_thread(_hide, key, folder)
            if code and jobs.exists() and self._environment == "modal":
                await _stop_modal_sandboxes(folder.name)

        printed = (folder / "harbor.log").read_text(errors="replace").strip()[-2000:]
        if code < 0 or (code and _PLATFORM_FAULT.search(printed)):
            raise TransientError(f"Harbor stopped with exit code {code}: {printed}")
        if code and not jobs.exists():
            # Harbor makes this folder when it has accepted everything but the task.
            raise SettingsError(f"Harbor refused the settings of the trials or the solver: {printed}")
        if code:
            return [Trial(None, folder, f"Harbor could not run the task: {printed}")] * times
        return [_read_trial(result.parent) for result in sorted(jobs.glob("job/*/result.json"))]


def _read_config(task: Path) -> dict[str, Any]:
    """`task.toml`, or nothing if it cannot be read. Then Harbor says why."""
    try:
        return tomllib.loads((task / "task.toml").read_text())
    except (OSError, ValueError):
        return {}


def _variables_read(task: Path, config: Mapping[str, Any]) -> list[str]:
    """The variables of this process that Harbor would give to the task.

    Harbor asks first about some, but not about those of a step or of a `docker-compose.yaml`.
    """
    names = re.findall(r'"\$\{(\w+)', json.dumps(config, default=str))
    for path in task.rglob("docker-compose.yaml"):
        names += re.findall(r"\$\{?(\w+)", path.read_text(errors="replace"))
    return sorted({name for name in names if name in os.environ or name == _KEY_VARIABLE})


def _has_time_limit(config: Mapping[str, Any]) -> bool:
    """Whether the task limits an agent's time."""
    try:
        return any("timeout_sec" in part.get("agent", ()) for part in (config, *config.get("steps", ())))
    except (TypeError, AttributeError):
        return False  # Harbor will not accept such a task.


def _agent(solver: AgentSettings | None, endpoint: Endpoint | None, *, limited: bool) -> dict[str, Any]:
    """Harbor's settings for the agent. They name the variable that holds the key, because Harbor saves them."""
    if solver is None or endpoint is None:
        return {"name": "oracle", "override_timeout_sec": None if limited else _HOUR_S}
    return {
        "name": solver.harness,
        # Harbor takes the part before the first slash as the kind of API.
        "model_name": f"openai/{solver.model}",
        # Claude Code adds `/v1` itself.
        "base_url": endpoint.url.rstrip("/").removesuffix("/v1") if solver.harness == "claude-code" else endpoint.url,
        "model_api_key_name": _KEY_VARIABLE,
        "kwargs": dict(solver.options),
        # The task's own limit holds if it is shorter. Harbor applies a maximum only to a task that has a limit.
        "max_timeout_sec": solver.turn_timeout_s,
        "override_timeout_sec": None if limited else solver.turn_timeout_s,
    }


async def _run_harbor(job: Path, log: Path, key: str) -> int:
    variables = {
        "HARBOR_TELEMETRY": "off",
        **os.environ,
        _KEY_VARIABLE: key,
        # So that a solver's `package.module:Class` is found where minicomb finds its own plug-ins.
        "PYTHONPATH": os.pathsep.join(path or os.getcwd() for path in sys.path),
        # The other kind of traceback can show the values of local variables.
        "TYPER_STANDARD_TRACEBACK": "1",
    }
    with log.open("wb") as output:
        process = await asyncio.create_subprocess_exec(
            *(sys.executable, "-P", "-m", "harbor.cli.main", "run", "--config", str(job)),
            env=variables,
            # If Harbor asks whether the task may read a variable, no input means no.
            stdin=asyncio.subprocess.DEVNULL,
            stdout=output,
            stderr=output,
            start_new_session=True,
        )
    try:
        async with asyncio.timeout(_LIMIT_S):
            return await process.wait()
    except TimeoutError:
        raise TransientError(f"Harbor did not finish within {_LIMIT_S} seconds") from None
    finally:
        if process.returncode is None:
            await _stop(process)


async def _stop(process: asyncio.subprocess.Process) -> None:
    """Tell Harbor to stop, and give it time to remove its sandboxes."""
    process.terminate()
    try:
        async with asyncio.timeout(_CLEANUP_S):
            await process.wait()
    except TimeoutError:
        os.killpg(process.pid, signal.SIGKILL)


async def _stop_modal_sandboxes(label: str) -> None:
    """Stop what is left of a run that did not finish. Harbor forgets a sandbox that Modal was still creating."""
    import modal

    async with asyncio.timeout(_CLEANUP_S):
        app = await modal.App.lookup.aio("__harbor__", create_if_missing=True)  # Harbor's own app.
        async for sandbox in modal.Sandbox.list.aio(app_id=app.app_id, tags={_LABEL: label}):
            await sandbox.terminate.aio()


def _hide(key: str, folder: Path) -> None:
    """Replace the key in every file. Harbor does so only for some agents, and not in its own log."""
    if len(key) < 8:
        return  # A placeholder, such as the `none` that a local service wants. Replacing it would damage files.
    for path in folder.rglob("*"):
        if path.is_file() and not path.is_symlink() and key.encode() in (content := path.read_bytes()):
            path.write_bytes(content.replace(key.encode(), b"[secret]"))


def _read_trial(folder: Path) -> Trial:
    """Read Harbor's `result.json`. Harbor calls a reward invalid when, for example, the solver's service failed."""
    result = json.loads((folder / "result.json").read_text())
    parts = (result, *(result["step_results"] or ()))
    faults = [part["exception_info"] for part in parts if part["exception_info"]]
    error = "; ".join(f"{fault['exception_type']}: {fault['exception_message']}" for fault in faults)
    if any(_PLATFORM_FAULT.search(fault["exception_traceback"]) for fault in faults):
        raise TransientError(f"the platform failed during a trial: {error}")
    rewards = (result["verifier_result"] or {}).get("rewards") or {}
    if not result["reward_valid"]:
        return Trial(None, folder, error or "the tests wrote no reward")
    # Harbor does not notice every fault of the service: Claude Code tries a refused key again until its time is up.
    if any(part["exception_info"] and (part["agent_result"] or {}).get("n_output_tokens") == 0 for part in parts):
        return Trial(None, folder, f"the solver's model never answered: {error}")
    if len(rewards) > 1 and "reward" not in rewards:
        return Trial(
            None, folder, f"the tests wrote several rewards, and none is called `reward`: {', '.join(rewards)}"
        )
    return Trial(float(rewards.get("reward", next(iter(rewards.values())))), folder)
