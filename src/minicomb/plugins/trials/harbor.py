"""The `harbor` trial runner: runs trials with the `harbor` command. It needs the `harbor` extra."""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import secrets
import signal
import sys
import tempfile
import tomllib
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import harbor  # noqa: F401  # It runs as a command, but without the extra this says so before the first trial.

from minicomb.errors import SettingsError, TransientError
from minicomb.protocols import Endpoint, Trial, Usage
from minicomb.settings import AgentSettings

_PASSED_ON = {
    *("PATH", "HOME", "USER", "LANG", "LC_ALL", "TZ", "TMPDIR", "XDG_RUNTIME_DIR", "SSH_AUTH_SOCK"),
    *("SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"),
    *("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_CERT_PATH", "DOCKER_TLS_VERIFY", "DOCKER_API_VERSION"),
}
"""The variables of this process that Harbor gets. None may hold a secret: a task can read any that it names."""
_MODAL_SETTINGS = ("token_id", "token_secret", "environment", "server_url")
_LABEL = "minicomb.trials"
"""The Modal tag that says which run of Harbor made a sandbox."""
_NOTHING = Usage(cost_usd=0)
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


@dataclass(frozen=True)
class _Price:
    """What a model costs, in US dollars per million tokens."""

    input: float
    cached_input: float
    output: float


class HarborRunner:
    def __init__(self, environment: str = "docker", prices: Mapping[str, Mapping[str, float]] | None = None) -> None:
        """`environment` is where the trials run: a type of Harbor environment, such as `docker` or `modal`.

        Harbor does not get this process's variables, so any other service has to work without a key in one.

        `prices` holds `input`, `cached_input` and `output` for a model's ID, in US dollars per million tokens. They
        give the cost of a solver where Harbor does not know it.
        """
        self._environment = environment
        self._prices = {model: _price(model, given) for model, given in (prices or {}).items()}

    async def run(
        self, task: Path, solver: AgentSettings | None, endpoint: Endpoint | None, *, times: int, out: Path
    ) -> Sequence[Trial]:
        out.mkdir(parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix="harbor-", dir=out)).resolve()
        if links := _links_out(task):
            error = f"the task may not have links that lead out of its folder: {', '.join(links)}"
            return [Trial(None, folder, error, _NOTHING)] * times

        jobs = folder / "jobs"
        environment: dict[str, Any] = {"type": self._environment}
        if self._environment == "modal":
            environment["kwargs"] = {"labels": {_LABEL: folder.name}}
        key_name = f"MINICOMB_KEY_{secrets.token_hex(8)}"
        job = {
            "jobs_dir": str(jobs),
            "job_name": "job",
            "n_samples": times,
            "n_concurrent_trials": times,
            "environment": environment,
            "agents": [_agent(solver, endpoint, key_name, limited=_has_time_limit(task))],
            "tasks": [{"path": str(task.resolve())}],
        }
        (folder / "job.json").write_text(json.dumps(job, indent=2))
        # Without a key, Harbor would look for one in variables such as OPENAI_API_KEY and send it to this endpoint.
        key = (endpoint.key if endpoint else None) or "no-key-needed"
        try:
            with tempfile.TemporaryDirectory() as home:
                variables = {name: value for name, value in os.environ.items() if name in _PASSED_ON}
                if self._environment == "modal":
                    _save_modal_settings(Path(home))
                    variables["HOME"] = home
                code = await _run_harbor(folder, {**variables, key_name: key})
        finally:
            await asyncio.to_thread(_hide, key, folder)
            if self._environment == "modal" and jobs.exists():
                await _stop_modal_sandboxes(folder.name)

        printed = (folder / "harbor.log").read_text(errors="replace").strip()[-2000:]
        if code < 0 or (code and _PLATFORM_FAULT.search(printed)):
            raise TransientError(f"Harbor stopped with exit code {code}: {printed}")
        if code and not jobs.exists():
            # Harbor makes this folder when it has accepted everything but the task.
            raise SettingsError(f"Harbor refused the settings of the trials or the solver: {printed}")
        if code:
            return [Trial(None, folder, f"Harbor could not run the task: {printed}", _NOTHING)] * times
        results = sorted(jobs.glob("job/*/result.json"))
        if len(results) != times:
            raise TransientError(f"Harbor wrote {len(results)} results for {times} trials: {printed}")
        price = self._prices.get(solver.model) if solver else None
        return [_read_trial(result.parent, has_solver=solver is not None, price=price) for result in results]


def _price(model: str, given: Mapping[str, float]) -> _Price:
    with suppress(AttributeError, TypeError, ValueError):
        numbers = {name: float(number) for name, number in given.items()}
        if all(0 <= number < math.inf for number in numbers.values()):
            return _Price(**numbers)
    wanted = "input, cached_input and output, each in US dollars per million tokens"
    raise SettingsError(f'the price of "{model}" needs three numbers, none below 0: {wanted}')


def _links_out(task: Path) -> list[str]:
    """The links that lead out of the task. Harbor would follow some and show the solver a file of this machine."""
    links = (path for path in task.rglob("*") if path.is_symlink())
    root = os.path.realpath(task)
    return sorted(
        str(link.relative_to(task)) for link in links if not Path(os.path.realpath(link)).is_relative_to(root)
    )


def _has_time_limit(task: Path) -> bool:
    """Whether the task limits the agent's time, in every step if it has steps."""
    try:
        config = tomllib.loads((task / "task.toml").read_text())
        steps = config.get("steps") or [{}]
        return "timeout_sec" in config.get("agent", ()) or all("timeout_sec" in step.get("agent", ()) for step in steps)
    except (OSError, ValueError, TypeError, AttributeError):
        return False  # Harbor will not accept such a task, and says why.


def _save_modal_settings(home: Path) -> None:
    """Write the file in which Modal looks for its token when no variable holds it."""
    from modal.config import config

    settings = {name: config.get(name) for name in _MODAL_SETTINGS}
    if settings["token_id"]:  # Without a token, Harbor finds no file and says how to log in.
        lines = [f"{name} = {json.dumps(value)}" for name, value in settings.items() if value]
        file = home / ".modal.toml"
        file.touch(mode=0o600)  # Modal warns when other users can read it.
        file.write_text("\n".join(["[default]", *lines]))


def _agent(solver: AgentSettings | None, endpoint: Endpoint | None, key_name: str, *, limited: bool) -> dict[str, Any]:
    """Harbor's settings for the agent. They name the variable that holds the key, because Harbor saves them."""
    if solver is None or endpoint is None:
        return {"name": "oracle", "override_timeout_sec": None if limited else _HOUR_S}
    return {
        "name": solver.harness,
        # Harbor takes the part before the first slash as the kind of API.
        "model_name": f"openai/{solver.model}",
        # Claude Code adds `/v1` itself.
        "base_url": endpoint.url.rstrip("/").removesuffix("/v1") if solver.harness == "claude-code" else endpoint.url,
        "model_api_key_name": key_name,
        "kwargs": dict(solver.options),
        # The task's own limit holds if it is shorter. Harbor applies the maximum only where there is a limit, and the
        # override to every step, so a step loses its own limit if another step has none.
        "max_timeout_sec": solver.turn_timeout_s,
        "override_timeout_sec": None if limited else solver.turn_timeout_s,
    }


async def _run_harbor(folder: Path, variables: Mapping[str, str]) -> int:
    """Run `job.json`. The task may read any of the `variables`."""
    with (folder / "harbor.log").open("wb") as output:
        process = await asyncio.create_subprocess_exec(
            *(sys.executable, "-P", "-m", "harbor.cli.main", "run", "--yes", "--config", str(folder / "job.json")),
            cwd=folder,
            env={
                **variables,
                "HARBOR_TELEMETRY": "off",
                # Harbor and LiteLLM would add the variables of a `.env` file that they find. Needs python-dotenv 1.2.
                "PYTHON_DOTENV_DISABLED": "1",
                # So that a solver's `package.module:Class` is found where minicomb finds its own plug-ins.
                "PYTHONPATH": os.pathsep.join(map(os.path.abspath, sys.path)),
                # The other kind of traceback can show the values of local variables.
                "TYPER_STANDARD_TRACEBACK": "1",
            },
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
    """Stop the sandboxes that Harbor forgot: when it gives up while Modal creates one, that one runs on."""
    import modal

    with suppress(Exception):  # The outcome of the trials matters more. Modal ends a sandbox after a day.
        async with asyncio.timeout(_CLEANUP_S):
            app = await modal.App.lookup.aio("__harbor__", create_if_missing=True)  # Harbor's own app.
            async for sandbox in modal.Sandbox.list.aio(app_id=app.app_id, tags={_LABEL: label}):
                await sandbox.terminate.aio()


def _hide(key: str, folder: Path) -> None:
    """Replace the key in every file. Harbor does so only for some agents, and not in its own log."""
    if len(key) < 8:
        return  # A placeholder, such as the `none` that a local service wants. Replacing it would damage files.
    for path in folder.rglob("*"):
        with suppress(PermissionError):  # Docker leaves files that belong to root when Harbor is killed.
            if path.is_file() and not path.is_symlink() and key.encode() in (content := path.read_bytes()):
                path.write_bytes(content.replace(key.encode(), b"[secret]"))


def _read_trial(folder: Path, *, has_solver: bool, price: _Price | None) -> Trial:
    """Read Harbor's `result.json`. Harbor calls a reward invalid when, for example, the solver's service failed."""
    try:
        result = json.loads((folder / "result.json").read_text())
    except ValueError as error:
        raise TransientError(f"Harbor did not finish writing a result: {error}") from error
    parts = (result, *(result["step_results"] or ()))
    faults = [part["exception_info"] for part in parts if part["exception_info"]]
    error = "; ".join(f"{fault['exception_type']}: {fault['exception_message']}" for fault in faults)
    if any(_is_of_the_platform(fault) for fault in faults):
        raise TransientError(f"the platform failed during a trial: {error}")
    # Harbor knows no numbers for the task's own solution, which uses no model.
    spent = [part["agent_result"] for part in parts if part["agent_result"]]
    usage = _usage(spent, price) if has_solver else _NOTHING
    rewards = (result["verifier_result"] or {}).get("rewards") or {}
    if not result["reward_valid"]:
        return Trial(None, folder, error or "the tests wrote no reward", usage)
    # Harbor does not notice every fault of the service: Claude Code tries a refused key again until its time is up.
    if any(part["exception_info"] and (part["agent_result"] or {}).get("n_output_tokens") == 0 for part in parts):
        return Trial(None, folder, f"the solver's model never answered: {error}", usage)
    if len(rewards) > 1 and "reward" not in rewards:
        error = f"the tests wrote several rewards, and none is called `reward`: {', '.join(rewards)}"
        return Trial(None, folder, error, usage)
    return Trial(float(rewards.get("reward", next(iter(rewards.values())))), folder, usage=usage)


def _is_of_the_platform(fault: Mapping[str, str]) -> bool:
    # The message can hold what the solver's commands printed, such as a traceback of its own.
    return bool(_PLATFORM_FAULT.search(fault["exception_traceback"].replace(fault["exception_message"], "")))


def _usage(steps: Sequence[Mapping[str, Any]], price: _Price | None) -> Usage | None:
    """What an agent used in all its steps. A number that Harbor does not know for one of them is unknown, but the
    `price` may give the cost."""

    def total(numbers: Sequence[Any]) -> Any:
        return None if None in numbers else sum(numbers)

    input_tokens = total([step.get("n_input_tokens") for step in steps])
    output_tokens = total([step.get("n_output_tokens") for step in steps])
    if input_tokens is None or output_tokens is None:
        return None
    return Usage(input_tokens, output_tokens, total([_cost(step, price) for step in steps]))


def _cost(step: Mapping[str, Any], price: _Price | None) -> float | None:
    input_tokens, cached, output_tokens = step["n_input_tokens"], step.get("n_cache_tokens"), step["n_output_tokens"]
    cost = step.get("cost_usd")
    # Some agents, such as mini-swe-agent, report 0 when they do not know the model's price.
    if cost or (cost == 0 and not input_tokens and not output_tokens):
        return cost
    # Harbor counts the cached tokens as input tokens too, but an agent may not.
    if price is None or cached is None or cached > input_tokens:
        return None
    dollars = (input_tokens - cached) * price.input + cached * price.cached_input + output_tokens * price.output
    return dollars / 1_000_000
