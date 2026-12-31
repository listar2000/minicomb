"""Runs the trials of `minicomb.harbor` with the `harbor` command. It needs the `harbor` extra."""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tomllib
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

from harbor.agents.factory import AgentFactory
from harbor.agents.installed.base import BaseInstalledAgent
from harbor.models.job.config import JobConfig
from harbor.models.trial.config import AgentConfig
from pydantic import ValidationError

from minicomb.errors import SettingsError, TransientError, instead
from minicomb.harbor import Trial
from minicomb.protocols import Endpoint, Usage
from minicomb.providers import ProviderSettings
from minicomb.settings import AgentSettings
from minicomb.waiting import in_thread

_PASSED_ON = {
    *("PATH", "HOME", "USER", "LANG", "LC_ALL", "TZ", "TMPDIR", "XDG_RUNTIME_DIR", "SSH_AUTH_SOCK"),
    *("SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"),
    *("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_CERT_PATH", "DOCKER_TLS_VERIFY", "DOCKER_API_VERSION"),
    *("MODAL_PROFILE", "MODAL_ENVIRONMENT"),
}
"""The variables of this process that Harbor always gets. None may hold a secret: a task can read any that it names."""
_OURS = {"jobs_dir", "job_name", "n_samples", "agents", "tasks", "datasets"}
"""What `run` decides in Harbor's job configuration."""
_NOTHING = Usage(cost_usd=0)
_HOUR_S = 3600
_LIMIT_S = 24 * _HOUR_S
"""Harbor limits each part of a trial itself, so this only ends a Harbor that hangs."""
_CLEANUP_S = 120
_LOOK_AGAIN_S = 2
"""How often to look how many trials have ended."""

_NO_COMPOSE = "unknown flag: --project-name"
"""What `docker compose` says without Compose."""
_COMPOSE = "Harbor runs these trials with Docker Compose"
_ANSWER_S = 30
"""How long Compose may take to answer before a run starts, when nothing else would end the wait."""

_CHECK_PLACE = """
import sys
from harbor.environments.factory import EnvironmentFactory
from harbor.models.job.config import JobConfig

where = JobConfig.model_validate_json(sys.stdin.read()).environment
try:
    EnvironmentFactory.run_preflight(where.type, where.import_path, where.kwargs)
except Exception as error:
    sys.exit(str(error))
"""
"""It is a program of its own, because Harbor looks for keys in the variables of its process."""

_UNBUILT = re.compile(r"ImageBuildError: Image build for (im-\w+) failed")
"""How Modal's error names an image that it could not build."""
_LOG_END = "Terminating task due to error"
"""How the last line of the log of such a build begins. It has the reason, or repeats the whole command that failed."""
_LOG_S = 60
_LATE_S = 12
"""How long to wait for the lines before the last one. Modal's log can have the last one first."""

_SERVICE_FAILED = re.compile(
    r"^(\S+ API error \()?(40[1-489]|429|5\d\d)\b(?!.*(flagged|refusal|content_policy))"
    r"|(connection|network|server).?error|timed out|stream ended|^provider returned error",
    re.IGNORECASE | re.DOTALL,
)
"""How `pi` says that the model's service is at fault. A refusal or a full context, often a 400, is the solver's own."""


class HarborRunner:
    def __init__(self, *, env: Mapping[str, str] | None = None, **job: Any) -> None:
        """`job` is Harbor's own job configuration, without what the call of `run` decides.

        Of this process's variables, Harbor gets only a few that hold no secret. `env` holds more, such as the key of
        the service where the trials run.
        """
        if ours := sorted(_OURS & job.keys()):
            raise SettingsError(f"minicomb itself sets {', '.join(ours)}; leave it out")
        self._env = env or {}
        # Without a version, Harbor also takes the keys of its first one, and drops some of them.
        self._job = {"schema_version": 2, **job}
        try:
            # Harbor ignores a key that it does not know, so a misspelled one would go unnoticed.
            self._environment = JobConfig.model_validate(self._job, extra="forbid").environment
        except ValidationError as error:
            wrong = (f"{'.'.join(map(str, each['loc']))}: {each['msg']}" for each in error.errors())
            raise SettingsError(f"Harbor does not accept these options: {'; '.join(wrong)}") from None

    def check_place(self) -> None:
        """Have Harbor check that it can use the place where the trials run. For Docker, `check` does it."""
        if self._environment.type == "docker":
            return
        command = (sys.executable, "-P", "-c", _CHECK_PLACE)
        given = json.dumps(self._job)
        try:
            asked = subprocess.run(
                command, input=given, env=self._variables(), capture_output=True, text=True, timeout=_ANSWER_S
            )
        except subprocess.TimeoutExpired:
            raise SettingsError(
                f"Harbor did not say within {_ANSWER_S} seconds whether it can run trials there"
            ) from None
        if asked.returncode:
            raise SettingsError(
                f"Harbor cannot run trials there: {asked.stderr.strip()[-2000:]}\n"
                "If a key is missing, name its variable in `pass_env`"
            )

    async def check(self, solver: AgentSettings, provider: ProviderSettings) -> None:
        """Harbor itself checks the options of its agents."""
        if ":" not in solver.harness and solver.harness not in (names := AgentFactory.registered_names()):
            raise SettingsError(f'Harbor has no agent "{solver.harness}"; {instead(solver.harness, names)}')
        # A plug-in of someone's own may give the address only later. Harbor takes none for a wrong one.
        reached = provider if provider.url else replace(provider, url="https://not.known.yet")
        config = AgentConfig(**_agent(solver, reached, "KEY", limited=True))
        try:
            AgentFactory.run_preflight(config, skip_credential_checks=True)
            runs_here = not issubclass(AgentFactory.get_agent_class_from_config(config), BaseInstalledAgent)
        except ValueError as error:
            raise SettingsError(f"Harbor says: {error}") from error
        where = self._environment
        if where.type == "docker":
            await _check_compose()
        # Singularity shares the network of this machine, and what somebody's own files or code do is not known.
        may_be_here = where.type == "singularity" or where.import_path or where.extra_docker_compose
        if provider.is_here and not runs_here and not may_be_here:
            raise SettingsError(
                f"Harbor runs {solver.harness} in a sandbox, where {provider.url} is not this machine; give the "
                f'provider "{provider.name}" an address that the sandbox can reach'
            )

    async def run(
        self,
        task: Path,
        solver: AgentSettings | None,
        endpoint: Endpoint | None,
        *,
        times: int,
        out: Path,
        forget: Callable[[], None],
        on_ended: Callable[[int], None] = lambda _: None,
    ) -> Sequence[Trial]:
        """Run the trials, or go on with those that an earlier start of the same call left in `out`. If they cannot be
        used, `forget` has to remove `out` and all that came after it. That start has to have had the same keys."""
        out = out.resolve()  # Harbor's own folder for the job, so that `harbor view` can show it.
        for log in out.parent.glob("*/harbor.log"):
            await _let_end(log)
        # Harbor may write into the task, and to go on, it has to find it at the same place.
        copy = out.with_name(f"{out.name}-task")
        [before] = _job_before(out).get("agents") or [{}]
        key_name = before.get("model_api_key_name") or f"MINICOMB_KEY_{secrets.token_hex(8)}"
        job = {
            "n_concurrent_trials": times,
            **self._job,
            "jobs_dir": str(out.parent),
            "job_name": out.name,
            "n_samples": times,
            "agents": [_agent(solver, endpoint, key_name, limited=_has_time_limit(task))],
            "tasks": [{"path": str(copy)}],
        }
        written = json.dumps(job, indent=2)
        # Harbor goes on with all that the old job says. So with another address, that would get the key of the new one.
        goes_on = _job_before(out) == json.loads(written)
        if goes_on:
            await in_thread(partial(_drop_half_results, out))
        else:
            await in_thread(forget)
            out.mkdir(parents=True)
            (out / "job.json").write_text(written)
        await in_thread(partial(shutil.rmtree, copy, ignore_errors=True))
        await in_thread(partial(shutil.copytree, task, copy, symlinks=True))
        try:
            if named := await in_thread(partial(self._key_in, copy)):
                return [Trial(None, out, named, _NOTHING)] * times
            return await self._run(solver, endpoint, key_name, times, out, goes_on, on_ended)
        finally:
            await in_thread(partial(shutil.rmtree, copy, ignore_errors=True))

    def _variables(self) -> dict[str, str]:
        """All that Harbor gets, without the key of the solver's provider."""
        return {
            **{name: value for name, value in os.environ.items() if name in _PASSED_ON},
            **self._env,
            # So that a solver's `package.module:Class` is found where minicomb finds its own plug-ins.
            "PYTHONPATH": os.pathsep.join(map(os.path.abspath, sys.path)),
            "HARBOR_TELEMETRY": "off",
            # Harbor and LiteLLM would add the variables of a `.env` file that they find. Needs python-dotenv 1.2.
            "PYTHON_DOTENV_DISABLED": "1",
            # The other kind of traceback can show the values of local variables.
            "TYPER_STANDARD_TRACEBACK": "1",
        }

    def _key_in(self, task: Path) -> str | None:
        """Why Harbor may not have this task, if that would give it a key of the place where the trials run."""
        place = (self._environment.type or "").partition("-")[0]  # `daytona-v2` has the keys of `daytona`.
        keys = [name for name in self._env if name.startswith(f"{place.upper()}_")]
        if place not in ("sail", "modal", "daytona") or not keys:
            return None
        try:
            # Not the text of the file, because TOML can write a letter in other ways.
            texts = {"task.toml": json.dumps(tomllib.loads((task / "task.toml").read_text()), default=str)}
            for file in task.rglob("*compose*.y*ml"):
                if file.is_file():  # Here Harbor too looks for names in the text, and passes on only those.
                    texts[str(file.relative_to(task))] = file.read_text(errors="replace")
        except (OSError, ValueError, RecursionError) as error:
            return f"Nobody can tell whether this task names the key of the place where the trials run: {error}"
        for name, text in texts.items():
            for key in keys:
                if re.search(rf"\$\{{?{key}(?![A-Za-z0-9_])", text):
                    return f"{name} names {key}, the key of the place where the trials run. Leave it out."
        return None

    async def _run(
        self,
        solver: AgentSettings | None,
        endpoint: Endpoint | None,
        key_name: str,
        times: int,
        out: Path,
        goes_on: bool,
        on_ended: Callable[[int], None],
    ) -> Sequence[Trial]:
        # Without a key, Harbor would look for one in variables such as OPENAI_API_KEY and send it to this endpoint.
        key = (endpoint.key if endpoint else None) or "no-key-needed"
        variables = self._variables()
        # Harbor keeps the trials that have ended, and runs only the others.
        command = ("job", "resume", "--job-path", str(out)) if goes_on else _RUN
        code = await _run_harbor(out, command, {**variables, key_name: key}, on_ended)

        printed = (out / "harbor.log").read_text(errors="replace").strip()[-2000:]
        if code < 0:
            raise TransientError(f"Harbor stopped with exit code {code}: {printed}")
        if code and goes_on:
            (out / "job.json").unlink()  # So the next try starts anew.
            raise TransientError(f"Harbor could not go on with the trials of an earlier start: {printed}")
        # Harbor makes this file when it has accepted everything but the task, and what a service needs installed.
        if code and (not (out / "job.log").exists() or "MissingExtraError" in printed):
            raise SettingsError(
                "Harbor refused the settings of the trials or the solver. If a key is missing, name its "
                f"variable in `pass_env` in [service.harbor]. Harbor says: {printed}"
            )
        if code:
            return [Trial(None, out, f"Harbor could not run the task: {printed}", _NOTHING)] * times
        results = sorted(out.glob("*/result.json"))
        if len(results) != times:
            raise TransientError(f"Harbor wrote {len(results)} results for {times} trials: {printed}")
        trials = [
            replace(_read_trial(result.parent, has_solver=solver is not None), judged=_judged(result.parent))
            for result in results
        ]
        if any(_NO_COMPOSE in (trial.error or "") for trial in trials):  # Nobody who repairs the task could change it.
            raise SettingsError(f"{_COMPOSE}, and this machine does not have it")
        trials = await _with_build_logs(trials, variables)
        if solver and _read_result(out)["stats"]["n_retries"]:
            # Harbor deletes a trial that it repeats, so nobody knows what that one spent.
            return [replace(trial, usage=None) for trial in trials]
        return trials


async def _check_compose() -> None:
    """Raise `SettingsError` when Docker or its Compose is missing or does not answer."""
    pipe = asyncio.subprocess.PIPE
    try:
        process = await asyncio.create_subprocess_exec(
            *("docker", "compose", "ls"), stdout=pipe, stderr=pipe, start_new_session=True
        )
    except FileNotFoundError:
        raise SettingsError(f"{_COMPOSE}, and there is no `docker` command") from None
    try:
        async with asyncio.timeout(_ANSWER_S):
            _, errors = await process.communicate()
    except TimeoutError:
        raise SettingsError(f"{_COMPOSE}, which does not answer within {_ANSWER_S} seconds") from None
    finally:
        if process.returncode is None:
            os.killpg(process.pid, signal.SIGKILL)  # The group, because `docker` starts Compose as another program.
            await process.wait()
    if process.returncode:
        said = errors.decode(errors="replace").strip().partition("\n")[0].rstrip(".")
        raise SettingsError(f"{_COMPOSE}, which does not work here: {said}")


def _has_time_limit(task: Path) -> bool:
    """Whether the task limits the agent's time, in every step if it has steps."""
    try:
        config = tomllib.loads((task / "task.toml").read_text())
        steps = config.get("steps") or [{}]
        return "timeout_sec" in config.get("agent", ()) or all("timeout_sec" in step.get("agent", ()) for step in steps)
    except (OSError, ValueError, TypeError, AttributeError):
        return False  # Harbor will not accept such a task, and says why.


def _agent(
    solver: AgentSettings | None, endpoint: Endpoint | ProviderSettings | None, key_name: str, *, limited: bool
) -> dict[str, Any]:
    """Harbor's settings for the agent. They name the variable that holds the key, because Harbor saves them."""
    if solver is None or endpoint is None:
        return {"name": "oracle", "override_timeout_sec": None if limited else _HOUR_S}
    return {
        "name": solver.harness,
        # Harbor takes the part before the first slash as the kind of API.
        "model_name": f"openai/{solver.model}",
        "base_url": endpoint.url,
        "model_api_key_name": key_name,
        "kwargs": dict(solver.options),
        # The task's own limit holds if it is shorter. Harbor applies the maximum only where there is a limit, and the
        # override to every step, so a step loses its own limit if another step has none.
        "max_timeout_sec": solver.reply_timeout_s,
        "override_timeout_sec": None if limited else solver.reply_timeout_s,
    }


def _job_before(out: Path) -> dict[str, Any]:
    """The job that an earlier start of the same call began in `out`, if Harbor got as far as to have it."""
    if not (out / "config.json").exists():
        return {}
    try:
        return json.loads((out / "job.json").read_text())
    except (OSError, ValueError):
        return {}


def _drop_half_results(out: Path) -> None:
    """Harbor repeats a trial with half a result, but leaves that one there too."""
    for result in out.glob("*/result.json"):
        try:
            json.loads(result.read_bytes())
        except ValueError:
            shutil.rmtree(result.parent)


async def _let_end(log: Path) -> None:
    """Wait for a Harbor that still writes `log`, because minicomb was killed and Harbor was not. It holds a lock on
    it for as long as it runs."""
    with log.open("ab") as opened:
        async with asyncio.timeout(_LIMIT_S):
            while True:
                try:
                    return fcntl.flock(opened, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    await asyncio.sleep(_LOOK_AGAIN_S)


_RUN = ("run", "--yes", "--config", "job.json")


async def _run_harbor(
    folder: Path, command: Sequence[str], variables: Mapping[str, str], on_ended: Callable[[int], None]
) -> int:
    """Run Harbor in `folder`. The task may read any of the `variables`."""
    with (folder / "harbor.log").open("wb") as output:
        fcntl.flock(output, fcntl.LOCK_EX)  # Harbor inherits it, see `_let_end`.
        process = await asyncio.create_subprocess_exec(
            *(sys.executable, "-P", "-m", "harbor.cli.main", *command),
            cwd=folder,
            env=variables,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=output,
            stderr=output,
            start_new_session=True,
        )
    told = 0
    try:
        async with asyncio.timeout(_LIMIT_S):
            while True:
                with suppress(TimeoutError):
                    return await asyncio.wait_for(process.wait(), _LOOK_AGAIN_S)
                with suppress(TransientError):  # Harbor has not written it yet, or is writing it now.
                    ended = _read_result(folder)["stats"]["n_completed_trials"]
                    if ended != told:
                        told = ended
                        on_ended(ended)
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


def _read_trial(folder: Path, *, has_solver: bool) -> Trial:
    """Read Harbor's `result.json`. Harbor calls a reward invalid when, for example, the solver's service failed."""
    result = _read_result(folder)
    parts = (result, *(result["step_results"] or ()))
    faults = [part["exception_info"] for part in parts if part["exception_info"]]
    error = "; ".join(f"{fault['exception_type']}: {fault['exception_message']}" for fault in faults)
    # Harbor knows no numbers for the task's own solution, which uses no model.
    spent = [part["agent_result"] for part in parts if part["agent_result"]]
    usage = _usage(spent) if has_solver else _NOTHING
    rewards = (result["verifier_result"] or {}).get("rewards") or {}
    # Harbor also grades a trial after an error that it does not know, such as one of the sandbox service. But it would
    # rather repeat that trial, so the reward says nothing about the solver.
    if not result["reward_valid"] or any(fault["policy"]["should_retry"] for fault in faults):
        return Trial(None, folder, error or "the tests wrote no reward", usage)
    # Harbor does not notice every fault of the service: Claude Code tries a refused key again until its time is up.
    if any(part["exception_info"] and (part["agent_result"] or {}).get("n_output_tokens") == 0 for part in parts):
        return Trial(None, folder, f"the solver's model never answered: {error}", usage)
    # And `pi` ends without an error when it gives up on a call to its model.
    for log in [] if faults else [*folder.glob("agent/pi.txt"), *folder.glob("steps/*/agent/pi.txt")]:
        if _SERVICE_FAILED.search(reason := _last_error(log)):
            return Trial(None, folder, f"the solver's model stopped answering: {reason}", usage)
    if len(rewards) > 1 and "reward" not in rewards:
        error = f"the tests wrote several rewards, and none is called `reward`: {', '.join(rewards)}"
        return Trial(None, folder, error, usage)
    reward = rewards["reward"] if "reward" in rewards else next(iter(rewards.values()))
    return Trial(float(reward), folder, usage=usage)


def _last_error(log: Path) -> str:
    """Why the last call in a log of `pi` failed. It is empty if the call did not fail."""
    last: dict[str, Any] = {}
    for line in log.read_text(errors="replace").split("\n"):
        if line.startswith('{"type":"turn_end"'):
            last = {}
            with suppress(ValueError):  # Harbor breaks a line at some characters of the answer in it.
                last = json.loads(line)["message"]
    return last.get("errorMessage") or "" if last.get("stopReason") == "error" else ""


async def _with_build_logs(trials: Sequence[Trial], variables: Mapping[str, str]) -> Sequence[Trial]:
    """The trials, whose errors also say why Modal could not build the task's image.

    Modal's error only names the command that shows the log, and Harbor keeps no more than the error. An agent that
    has to repair the Dockerfile cannot run that command."""
    for image in {match[1] for trial in trials if (match := _UNBUILT.match(trial.error or ""))}:
        if log := await _build_log(image, variables):
            told = f"\nThe end of the build log:\n{log}"
            trials = [
                replace(trial, error=trial.error + told) if trial.error and image in trial.error else trial
                for trial in trials
            ]
    return trials


async def _build_log(image: str, variables: Mapping[str, str]) -> str:
    """Why a build failed: the end of what its last step printed, and of the log's last line. It is empty when Modal
    does not give the whole log."""
    with suppress(TimeoutError):
        async with asyncio.timeout(_LOG_S):
            ended = False
            while True:
                process = await asyncio.create_subprocess_exec(
                    *(sys.executable, "-P", "-m", "modal", "image", "logs", image),
                    env=variables,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                try:
                    printed, _ = await process.communicate()
                finally:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()
                if process.returncode:
                    break
                log, starts, last = printed.decode(errors="replace").strip().partition(_LOG_END)
                if starts and ended:
                    # What comes before the step differs each time, so `patience` would never see the same problem.
                    step = "".join(log.rpartition("\n=> Step")[1:]).strip()
                    last = last if len(last) <= 500 else f": [...]{last[-500:]}"
                    return f"{step[-2000:]}\n{starts}{last}"
                ended = bool(starts)
                await asyncio.sleep(_LATE_S if ended else 0.5)
    return ""


def _read_result(folder: Path) -> dict[str, Any]:
    try:
        return json.loads((folder / "result.json").read_text())
    except (OSError, ValueError) as error:
        raise TransientError(f"Harbor did not finish writing a result: {error}") from error


def _usage(steps: Sequence[Mapping[str, Any]]) -> Usage | None:
    """What an agent used in all its steps. A number that Harbor does not know for one of them is unknown."""

    def total(numbers: Sequence[Any]) -> Any:
        return None if None in numbers else sum(numbers)

    input_tokens = total([step.get("n_input_tokens") for step in steps])
    output_tokens = total([step.get("n_output_tokens") for step in steps])
    if input_tokens is None or output_tokens is None:
        return None
    return Usage(
        input_tokens,
        output_tokens,
        cost_usd=total([_cost(step) for step in steps]),
        is_estimate=True,  # Harbor looks up what the company that made the model asks.
        cache_read_tokens=sum(step.get("n_cache_tokens") or 0 for step in steps),
        is_sum=True,
    )


def _judged(trial: Path) -> tuple[tuple[str, Usage], ...]:
    """What Harbor's rewardkit says about each judge. The tests write its file, so anything can be in there."""
    files = (*trial.glob("verifier/reward-details.json"), *trial.glob("steps/*/verifier/reward-details.json"))
    # With `auto_mounting`, the tests can leave a link there to any file of this machine.
    own = (file for file in files if file.is_file() and file.resolve().is_relative_to(trial.resolve()))
    return tuple(judge for file in own for judge in _judges_in(file))


def _judges_in(file: Path) -> Sequence[tuple[str, Usage]]:
    parts: list[Mapping[str, Any]] = []
    try:
        json.loads(file.read_text(), object_hook=lambda part: parts.append(part) or part)
    except (OSError, ValueError, RecursionError):
        return []
    judges = [part for part in parts if isinstance(part.get("judge"), dict) and "model" in part["judge"]]
    return [(str(part["judge"]["model"] or ""), _judge_usage(part.get("usage"))) for part in judges]


def _judge_usage(spent: Any) -> Usage:
    def number(name: str) -> Any:
        told = spent.get(name) if isinstance(spent, dict) else 0
        return told if type(told) in (int, float) and 0 <= told < 1e12 else 0

    return Usage(
        number("input_tokens"),
        number("output_tokens"),
        cost_usd=number("cost_usd") or None,  # It says 0 for a model without a price.
        is_estimate=True,  # Mostly it looks up what the company that made the model asks.
        cache_read_tokens=number("cache_read_input_tokens"),
        cache_write_tokens=number("cache_creation_input_tokens"),
        is_sum=True,
    )


def _cost(step: Mapping[str, Any]) -> float | None:
    # Some agents, such as mini-swe-agent, report 0 when they do not know the model's price.
    used_tokens = step["n_input_tokens"] or step["n_output_tokens"]
    cost = step.get("cost_usd")
    return None if cost == 0 and used_tokens else cost
