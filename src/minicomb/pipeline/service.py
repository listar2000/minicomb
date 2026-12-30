"""Services: work that a pipeline has done outside its sandbox, on a copy of some files, with a result it can read."""

from __future__ import annotations

import asyncio
import os
import re
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from copy import copy as copy_of
from functools import partial
from inspect import Parameter, signature
from pathlib import Path
from types import get_original_bases
from typing import Any, ClassVar, Protocol, Self, get_args, get_origin

from minicomb.engine.codec import sources_of, versions_in
from minicomb.engine.context import (
    agent_settings,
    emit,
    emit_usage,
    kept_folder,
    outlives_machine,
    plugin,
    retrying,
    save_start,
    saved_call,
    started,
    uses_service,
)
from minicomb.engine.plugins import services
from minicomb.errors import FileProblem, SettingsError, TransientError
from minicomb.pipeline.agent import Agent
from minicomb.pipeline.sandbox import version_of
from minicomb.protocols import Endpoint, Usage
from minicomb.providers import ProviderSettings
from minicomb.settings import AgentSettings, made_of
from minicomb.workspace import KeptFolder, NotAwaited, Version, Workspace, awaited, kept_version


class Job:
    """One call of a service, for the class that does the work."""

    def __init__(self, folder: Path, out: Path, service: str, agent: Agent | None) -> None:
        self.folder = folder
        """A copy of the files on this computer, for this try alone. No link in it leads out."""
        self.out = out
        """A folder that stays in the record, with every known key replaced. It is empty, except as `Service.resumes`
        says."""
        self.kept: Version = kept_version(out)
        """The files of `out`, to return: the pipeline can read them, copy them or give them to an agent."""
        self.reusable = True
        """Set it to False when the result says too little, and a later run makes the call again. In a check, that
        changes nothing: its verdict is saved with the loop or the `verify` around it."""
        self._service = service
        self._agent = agent
        self._owed: AgentSettings | None = None

    def model(self, agent: Agent) -> tuple[AgentSettings, Endpoint]:
        """What an agent's table says, and the address and key of its model, for a program that runs the agent.
        It has to be the one that the call got as an argument, because the call depends only on that one."""
        if not self._agent or agent.name != self._agent.name:
            raise TypeError(f"{self._service} can run only one agent in a call, and has to get it as an argument")
        settings = agent_settings(agent.name)
        if settings.service != self._service:
            needs = f'service = "{self._service}"'
            raise SettingsError(f"agent.{agent.name}: its table needs `{needs}`, because that service is to run it")
        self._settle()
        self._owed = settings
        return settings, plugin("provider", settings.provider)

    def spent(self, agent: AgentSettings, *usages: Usage | None) -> None:
        """Add to the cost of the run what an agent spent. None means that nobody knows."""
        self._owed = None
        for usage in usages:
            emit_usage(agent, usage or Usage())

    def _settle(self) -> None:
        """If the model that was asked for last has no `spent`, its cost is unknown, and the run says so."""
        if self._owed:
            self.spent(self._owed, None)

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
    checks before a run starts, or `dict[str, Any]` for a program that checks them itself.
    """

    name: ClassVar[str]
    """What its table in the settings and its folder in the record are called."""
    keys: ClassVar[Sequence[str]] = ()
    """The environment variables that it always needs. The settings still have to name them in `pass_env`."""
    resumes: ClassVar[bool] = False
    """Whether `run` goes on where it was interrupted. Then `job.out` still has what an earlier start of the same call
    wrote, such as finished parts or the ID of a job elsewhere. Otherwise it is always empty, and `run` starts anew."""

    options: O
    """What the settings say. It is there from `check` on, and not yet when the pipeline's file is imported."""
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
        """Raise `SettingsError` for `options` and `env` that cannot work. It is called before a run starts."""

    async def check_agent(self, agent: AgentSettings, provider: ProviderSettings) -> None:
        """Raise `SettingsError` for an agent that this service cannot run. It is called before a run starts, for each
        agent whose table names the service."""
        raise SettingsError(f"the service {self.name} runs no agents")

    @abstractmethod
    async def run(self, job: Job, *args: Any, **kwargs: Any) -> Any:
        """Do the work, with any arguments and any result that a saved call can have. A version can be an argument only
        if a service made it, because any other is on the machine of the item, which may be lost by then.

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

        Nothing reaches the workspace, and the call goes on when the machine of the item is lost.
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
    reusable = True

    async def once(copy: Path) -> Any:
        nonlocal reusable
        folder = await kept_version(copy).fetch()  # `run` may have changed the last one.
        before = started()
        group, who = f"services/{name}", agent.name if agent else "call"
        async with kept_folder(group, who, before and before.source.path) as out:
            if does.resumes and not before:
                await save_start(kept_version(out))
            emit("service_files", folder=f"{group}/{out.name}")
            job = Job(folder, out, name, agent)
            is_over = True
            try:
                result = await does.run(job, *args, **kwargs)
                is_over = not job.reusable
            except (TransientError, asyncio.CancelledError):
                is_over = False
                raise
            finally:
                job._settle()
                if is_over:  # The next start would only find again what was not good enough.
                    await save_start(None)
            reusable = job.reusable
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
            emit("service_ended")

    arguments = {"files": sent, "arguments": dict(given)}
    return await saved_call(name, None, arguments, body, sees=(), reuse=lambda _: "always" if reusable else "never")
