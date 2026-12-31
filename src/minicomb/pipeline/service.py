"""Services: work that a pipeline has done outside its sandbox, on a copy of some files, with a result it can read."""

from __future__ import annotations

import asyncio
import json
import os
import re
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from copy import copy as copy_of
from dataclasses import replace
from functools import partial
from inspect import Parameter, signature
from pathlib import Path
from types import get_original_bases
from typing import Any, ClassVar, Protocol, Self, get_args, get_origin

from minicomb.engine.codec import decode, encode, sources_of, versions_in
from minicomb.engine.context import (
    agent_settings,
    emit,
    emit_usage,
    has_returned,
    kept_folder,
    outlives_machine,
    plugin,
    retrying,
    save_start,
    saved_call,
    secrets,
    started,
    uses_service,
)
from minicomb.engine.plugins import services
from minicomb.engine.secrets import is_trace_of, trace_of
from minicomb.errors import FileProblem, SettingsError, TransientError
from minicomb.pipeline.agent import Agent
from minicomb.pipeline.sandbox import version_of
from minicomb.protocols import Endpoint, Usage
from minicomb.providers import ProviderSettings
from minicomb.settings import AgentSettings, made_of
from minicomb.waiting import in_thread
from minicomb.workspace import KeptFolder, NotAwaited, Version, Workspace, awaited, kept_version


class Job:
    """One call of a service, for the class that does the work."""

    def __init__(self, folder: Path, out: Path, service: str, agent: Agent | None) -> None:
        self.folder = folder
        """A copy of the files on this computer, for this try alone. No link in it leads out: one that does is an error,
        because it would send a file of this computer."""
        self.out = out
        """A folder that stays in the record, with every known key replaced. It is empty, except as `Service.resumes`
        says."""
        self.kept: Version = kept_version(out)
        """The files of `out`, to return: the pipeline can read them, copy them or give them to an agent."""
        self.reusable = True
        """Set it to False when the result says too little, and a later run makes the call again. In a check, that
        changes nothing: its verdict is saved with the loop or the `verify` around it. If a check cannot judge such a
        result, let it raise `TransientError`."""
        self._service = service
        self._agent = agent
        self._owed: list[AgentSettings] = []

    def model(self, agent: Agent) -> tuple[AgentSettings, Endpoint]:
        """What an agent's table says, and the address and key of its model, for a program that runs the agent.
        It has to be the one that the call got as an argument, because the call depends only on that one."""
        if not self._agent or agent.name != self._agent.name:
            raise TypeError(f"{self._service} can run only one agent in a call, and has to get it as an argument")
        settings = agent_settings(agent.name)
        if settings.service != self._service:
            needs = f'service = "{self._service}"'
            raise SettingsError(f"agent.{agent.name}: its table needs `{needs}`, because that service is to run it")
        self._owed.append(settings)
        return settings, plugin("provider", settings.provider)

    def spent(self, *usages: Usage | None, of: AgentSettings | str = "") -> None:
        """Say what the service spent, such as `job.spent(Usage(cost_usd=0.02))`. Minicomb adds it to the cost of the
        run as it is. None means that nobody knows.

        `of` is the agent that spent it since one `model`, or the ID of another model. If the service knows only the
        tokens, minicomb estimates what they cost with that model. A `model` without a `spent` has an unknown cost."""
        if not isinstance(of, str):
            del self._owed[-1:]
        for usage in usages:
            emit_usage(of, usage or Usage(), self._service)

    def _settle(self) -> None:
        """Each `model` that got no `spent` has an unknown cost, and the run says so."""
        while self._owed:
            self.spent(None, of=self._owed[-1])

    def tell(self, line: str) -> None:
        """Show a line about how it goes, in place of the last one. The final one stays on the pages of the run."""
        emit("service_told", text=line)

    async def retrying[T](self, part: Callable[[], Awaitable[T]]) -> T:
        """Repeat only this part after a `TransientError`, and not what was done and paid for before it."""
        return await retrying(part)


class _Runs[**P, T](Protocol):
    """A service, by the arguments and the result of its `run`, so that a call of it has the same ones."""

    def run(self, job: Job, /, *args: P.args, **kwargs: P.kwargs) -> Coroutine[Any, Any, T]: ...


_BY_PLACE = (Parameter.POSITIONAL_ONLY, Parameter.POSITIONAL_OR_KEYWORD)


class Service[O](ABC):
    """Work that a pipeline has done outside its sandboxes, on a copy of some files. Write a subclass, make one object
    of it beside the pipeline, `render = Render()`, and call that: `await render(ws.at("site"), width=800)`.

    `Service[RenderOptions]` says what `options` in the table `[service.<name>]` has to be: a dataclass, which minicomb
    checks before a run starts, or `dict[str, Any]` for a program that checks them itself. A field can be a
    `str`, `bool`, `int` or `float`, a `list` of them, a `dict` from `str` to them, `Any`, or one of these `| None`.

    A service cannot change the workspace. It returns files, and the pipeline decides what to copy, or which agent gets
    them as `reading`. Its code runs on this computer, as the pipeline's own does. Each run has an object of its own, so
    no two runs share what `run` keeps in `self`.
    """

    name: ClassVar[str]
    """What its table in the settings and its folder in the record are called."""
    keys: ClassVar[Sequence[str]] = ()
    """The environment variables that it always needs. The settings still have to name them in `pass_env`, so
    that a person decides which keys go where. A key never belongs in `options`, because the record shows those."""
    resumes: ClassVar[bool] = False
    """Whether `run` goes on where it was interrupted. Then `job.out` still has what an earlier start of the same call
    wrote, such as finished parts or the ID of a job elsewhere. If the service got other keys since then, it is empty,
    as it always is without this, and `run` starts anew."""

    options: O
    """What the settings say. It is there from `check` on, and not yet when the pipeline's file is imported, so
    the class can have no `__init__`."""
    env: Mapping[str, str]
    """The variables that `pass_env` names, with their values. They are there as long as `options`."""

    _kind: ClassVar[Any]

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if not re.fullmatch(r"[A-Za-z0-9_-]+", getattr(cls, "name", "")):
            raise TypeError(f'{cls.__name__} needs a `name` of letters, digits, - and _, such as name = "render"')
        if "__init__" in cls.__dict__:
            raise TypeError(f"{cls.__name__} cannot have an `__init__`: the settings are not known yet; use `check`")
        _, *taken = signature(cls.run).parameters.values()
        if not taken or taken[0].kind not in _BY_PLACE:
            raise TypeError(f"`run` of {cls.__name__} needs a name for the job, as in `async def run(self, job)`")
        kinds = [get_args(base)[0] for base in get_original_bases(cls) if get_origin(base) is Service]
        if not kinds and not hasattr(cls, "_kind"):
            raise TypeError(
                f"say what the options of {cls.__name__} are, as in `class {cls.__name__}(Service[Options])`"
            )
        cls._kind = kinds[0] if kinds else cls._kind

    def __init__(self) -> None:
        other = type(services.get(self.name, self))
        if (other.__module__, other.__qualname__) != (type(self).__module__, type(self).__qualname__):
            raise TypeError(f'{type(self).__name__} and {other.__name__} both have the name "{self.name}"')
        self._source = sources_of(type(self))
        services[self.name] = self

    def check(self) -> None:  # noqa: B027 - Most services need none.
        """Raise `SettingsError` for `options` and `env` that cannot work. It is called before a run starts. Most
        services need none."""

    async def check_agent(self, agent: AgentSettings, provider: ProviderSettings) -> None:
        """Raise `SettingsError` for an agent that this service cannot run. It is called before a run starts, for each
        agent whose table names the service."""
        raise SettingsError(f"the service {self.name} runs no agents")

    @abstractmethod
    async def run(self, job: Job, *args: Any, **kwargs: Any) -> Any:
        """Do the work, with any arguments and any result that a saved call can have. A version can be an argument only
        if a service made it, because any other is on the machine of the item, which may be lost by then. What a
        service made for another item has to be copied into the workspace first, with `ws.copy`. A result that cannot be
        saved is an error, also in a check, and so is a dictionary in which replacing keys makes two names equal.

        Raise `TransientError` for what may pass, and minicomb calls it again with a new copy.

        It has to be idempotent: it can start again after an error, Ctrl-C or a crash, also when its work was already
        done and only the result got lost. So starting twice may cost time or money, but must do no harm, such as
        sending something twice.
        """

    def in_run(self, options: Mapping[str, Any], env: Mapping[str, str]) -> Self:
        """The object that works in one run. Minicomb calls this, and no two runs share what `run` keeps in `self`."""
        if missing := [key for key in self.keys if key not in env]:
            raise SettingsError(f"it needs {missing[0]}; name it in `pass_env` in [service.{self.name}]")
        mine = copy_of(self)
        mine.options = made_of(self._kind, options, "options")
        mine.env = env
        return mine

    def __call__[**P, T](
        self: _Runs[P, T], files: Workspace | Version | Path, *args: P.args, **kwargs: P.kwargs
    ) -> NotAwaited[T]:
        """Send a copy of `files`, and return what `run` returns. A finished call is reused like any other.

        The call goes on when the machine of the item is lost.
        """
        return _call(self, files, *args, **kwargs)


@awaited
async def _call(service: Any, files: Workspace | Version | Path, *args: Any, **kwargs: Any) -> Any:
    name = service.name
    sent = version_of(files)
    does = plugin("service", name)
    bound = signature(does.run).bind(None, *args, **kwargs)
    bound.apply_defaults()
    _, *given = bound.arguments.items()
    if any(not isinstance(version.source, KeptFolder) for version in versions_in(dict(given))):
        # It would be read from the machine of the item, which may be lost by then.
        raise TypeError(f"{name} gets files only as its first argument; put all that it needs in that folder")
    agents = [value for _, value in given if isinstance(value, Agent)]
    if len(agents) > 1:
        raise TypeError(f"{name} can run only one agent in a call, and has to get it as an argument")
    agent = agents[0] if agents else None
    settings = agent_settings(agent.name) if agent else None
    reusable, returned = True, False

    async def once(copy: Path) -> Any:
        nonlocal reusable, returned
        folder = await kept_version(copy).fetch()  # `run` may have changed the last one.
        group, who = f"services/{name}", agent.name if agent else "call"
        before = keys = left = None
        if does.resumes:
            endpoint = plugin("provider", settings.provider) if settings else None
            keys = json.dumps([endpoint and endpoint.key, sorted(does.env.items())])
            left = started()
            if isinstance(left, tuple) and await in_thread(is_trace_of, left[1], keys):
                before = left[0].source.path
        async with kept_folder(group, who, before) as out:
            if keys is not None and not before:
                await save_start((kept_version(out), await in_thread(trace_of, keys)))
                if left:
                    emit("service_told", text=f"a key has changed, so it starts anew in {out.name}")
            emit("service_files", folder=f"{group}/{out.name}", resumes=started() is not None)
            job = Job(folder, out, name, agent)
            is_over = True
            try:
                result = await does.run(job, *args, **kwargs)
                returned = True
                result = _without_keys(name, result)
                is_over = not job.reusable
            except (TransientError, asyncio.CancelledError):
                is_over = False
                raise
            finally:
                job._settle()
                if is_over:  # The next start would only find again what was not good enough.
                    await save_start(None)
            if reusable := job.reusable:
                has_returned(result)
            return result

    async def body(*_: object) -> Any:
        uses_service(name)
        if agent:
            agent_settings(agent.name)
        emit("service_started", agent=agent.name if agent else name, model=settings.model if settings else "")
        try:
            copy = await sent.fetch()  # Without the links that lead out: they would send a file of this computer.
            if links := [name for name in await sent.files() if not os.path.lexists(copy / name)]:
                raise FileProblem(
                    f"{links[0]} is a link that leads out of the folder; put what it leads to in its place"
                )
            outlives_machine()  # So nothing after this may ask it for anything.
            return await retrying(partial(once, copy))
        finally:
            emit("service_ended", returned=returned)

    arguments = {"files": sent, "arguments": dict(given)}
    return await saved_call(name, None, arguments, body, sees=(), reuse=lambda _: "always" if reusable else "never")


def _without_keys(service: str, result: Any) -> Any:
    """What a service returned, with keys replaced as in its files. A result that is not saved, as in a check, needs it
    too, because the pipeline may send it to a model. Raise `TypeError` when that would not leave the same result."""
    clean, versions = secrets().clean, list[Version]()

    def save(version: Version) -> list[Any]:
        versions.append(version)
        return [len(versions) - 1, version.folder]

    def load(told: list[Any]) -> Version:
        return replace(versions[told[0]], folder=told[1])

    try:
        encoded = encode(result, save)
        if (cleaned := clean(encoded)) == encoded:
            return result
        if _size(cleaned) == _size(encoded):  # Two names in a dictionary may differ only by a key.
            found = decode(cleaned, load)
            left = encode(found, lambda version: version.folder)
            if clean(left) == left:  # A function comes back with the defaults that it had.
                return found
    except (TypeError, LookupError):
        pass  # The text of this error can have a key, so nobody may get it.
    raise TypeError(
        f"minicomb cannot save what {service} returned, or cannot take a key out of it. Return JSON values, tuples, "
        "versions, paths, and dataclasses from the top of a module. The names in a dictionary have to be text, and to "
        "differ by more than a key."
    )


def _size(encoded: Any) -> int:
    """How many values there are in some JSON."""
    inner = encoded.values() if isinstance(encoded, dict) else encoded if isinstance(encoded, list) else ()
    return 1 + sum(map(_size, inner))
