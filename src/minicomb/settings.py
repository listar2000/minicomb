"""The settings: what each name in a pipeline means. See docs/run/settings.md."""

from __future__ import annotations

import importlib
import inspect
import operator
import tomllib
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import MISSING, dataclass, field, fields, is_dataclass, replace
from importlib.metadata import version
from pathlib import Path
from types import NoneType, UnionType
from typing import Any, Union, get_args, get_origin, get_type_hints

from minicomb.errors import SettingsError, instead, misspelling_of
from minicomb.providers import BUILT_IN, KINDS, ProviderSettings, home, is_alias

DEFAULT = "default"
"""The table used for a name that has no table of its own."""

_VERSION = version("minicomb")
SOURCE = "main" if ".dev" in _VERSION else f"v{_VERSION}"
"""The branch or the tag of this version in minicomb's repository."""

_NAMED = ("agent", "llm", "decider", "provider", "sandbox", "service")
"""The tables that hold one table for each name."""

_TABLES = ("run", "pipeline", *_NAMED)

_BUILT_IN = {
    "harness": {
        "claude-code": "minicomb.plugins.harnesses.claude_code:ClaudeCodeHarness",
        "pi": "minicomb.plugins.harnesses.pi:PiHarness",
    },
    "provider": dict.fromkeys(KINDS, "minicomb.plugins.endpoint:OpenAIEndpoint"),
    "sandbox": {
        "docker": "minicomb.plugins.sandboxes.docker:DockerProvider",
        "modal": "minicomb.plugins.sandboxes.modal:ModalProvider",
        "sail": "minicomb.plugins.sandboxes.sail:SailProvider",
    },
}

_EXTRAS = ("modal", "sail", "harbor")
"""The built-in plug-ins that need an extra from pyproject.toml, which has the same name."""

_FROM_TOML: Mapping[Any, tuple[type, ...]] = {
    str: (str,),
    bool: (bool,),
    int: (int,),
    float: (int, float),
    Path: (str,),
    Mapping[str, Any]: (dict,),
    Mapping[str, str]: (dict,),
    Sequence[str]: (list,),
    NoneType: (),
}
"""The TOML types that a field takes, by the type in its dataclass. TOML cannot write None."""

_IN_WORDS: Mapping[type, str] = {
    str: "a string",
    bool: "true or false",
    int: "a whole number",
    float: "a decimal number",
    dict: "a table",
    list: "an array",
}

_LIMITS = {"at least": operator.ge, "above": operator.gt}
"""The limits that a number's field can have in its `metadata`."""


@dataclass(frozen=True)
class RunSettings:
    at_once: int = field(default=4, metadata={"at least": 1})
    """How many items run at the same time."""
    attempts: int = field(default=3, metadata={"at least": 1})
    """How many attempts a loop gets, unless the call says otherwise."""
    retries: int = field(default=6, metadata={"at least": 0})
    """How often an operation is tried again after a transient error."""
    retry_wait_s: float = field(default=5, metadata={"at least": 0})
    """The wait before the first retry. Each later wait is twice as long."""
    item_timeout_s: float | None = field(default=None, metadata={"above": 0})
    """It counts over all pauses and crashes, but not during them. An item that ended has all of it again."""


@dataclass(frozen=True)
class SandboxSettings:
    name: str = DEFAULT
    use: str = "docker"
    image: str | None = "python:3.12"
    """None in a table that has a `build`."""
    build: Path | None = None
    cpus: float = field(default=2, metadata={"above": 0})
    memory_mb: int = field(default=4096, metadata={"above": 0})
    network: bool = True
    lifetime_s: float = field(default=6 * 3600, metadata={"above": 0})
    """The provider stops a sandbox after this long, even in the middle of a loop."""
    options: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentSettings:
    name: str = DEFAULT
    harness: str = "pi"
    model: str = ""
    """The ID that its provider uses."""
    provider: str = ""
    """The alias that the settings have in front of the model."""
    reply_timeout_s: float = field(default=3600, metadata={"above": 0})
    """A longer reply is stopped, and the checks run on the files as they are then."""
    options: Mapping[str, Any] = field(default_factory=dict)
    """The own settings of the harness's program."""
    service: str = ""
    """The service that runs this agent, such as `harbor`. The other keys then mean what that service says, and it has
    no sandbox here."""
    pass_env: Sequence[str] = ()
    """The environment variables that its sandbox gets, such as the key of a service. `default` cannot
    have any."""
    env: Mapping[str, str] = field(default_factory=dict)
    """Variables for its sandbox that are no secret, such as a region."""
    privileged: bool = False
    """Whether it has all rights on the machine of its item, as with `docker run --privileged`, so that Docker works.
    The other agents of the item share that machine, so it could reach them."""
    company: str = ""
    """The only one that may run the model, if the provider has several. Without it, that is whoever gives the first
    answer of a session, for the whole session."""


@dataclass(frozen=True)
class LLMSettings:
    name: str = DEFAULT
    model: str = ""
    provider: str = ""
    options: Mapping[str, Any] = field(default_factory=dict)
    company: str = ""
    """As for an agent."""


@dataclass(frozen=True)
class DeciderSettings(LLMSettings):
    """The same keys as for an LLM."""


type ModelSettings = AgentSettings | LLMSettings | DeciderSettings


@dataclass(frozen=True)
class ServiceSettings:
    name: str = DEFAULT
    options: Mapping[str, Any] = field(default_factory=dict)
    pass_env: Sequence[str] = ()
    """The environment variables that it finds in `self.env`, such as its key."""


@dataclass(frozen=True)
class Settings:
    run: RunSettings = RunSettings()
    agents: Mapping[str, AgentSettings] = field(default_factory=dict)
    llms: Mapping[str, LLMSettings] = field(default_factory=dict)
    deciders: Mapping[str, DeciderSettings] = field(default_factory=dict)
    providers: Mapping[str, ProviderSettings] = field(default_factory=dict)
    """Those that an agent, an LLM or a decider uses."""
    sandboxes: Mapping[str, SandboxSettings] = field(default_factory=dict)
    services: Mapping[str, ServiceSettings] = field(default_factory=dict)
    pipeline: Mapping[str, Any] = field(default_factory=dict)
    """Keyword arguments for the pipeline."""

    def service(self, name: str) -> ServiceSettings:
        return self.services.get(name, ServiceSettings(name))

    def agent(self, name: str) -> AgentSettings:
        """The settings of `name`, or of `default` under that name. Raise `SettingsError` when neither exists, or when
        it has no model."""
        return _with_model("agent", _look_up("agent", name, self.agents))

    def llm(self, name: str) -> LLMSettings:
        return _with_model("llm", _look_up("llm", name, self.llms))

    def decider(self, name: str) -> DeciderSettings:
        return _with_model("decider", _look_up("decider", name, self.deciders))

    def provider(self, alias: str) -> ProviderSettings:
        if alias not in self.providers:
            raise SettingsError(f'the settings have no provider "{alias}"; {instead(alias, self.providers)}')
        return self.providers[alias]

    def sandbox(self, name: str) -> SandboxSettings:
        """As `agent`, but Docker with its defaults when the settings have no sandbox table at all."""
        return _look_up("sandbox", name, self.sandboxes) if self.sandboxes else SandboxSettings(name)


def load_settings(path: Path | None, overrides: Mapping[str, str] | None = None, folder: Path = Path()) -> Settings:
    """Read `minicomb.toml`, and find the providers that it uses. `path` None gives the defaults, as in `folder`.

    A provider is one of the file's own, or else one that this machine has registered, or else a built-in one.

    `overrides` maps a dotted key, such as `agent.writer.model`, to a value, read as TOML when it parses and as a
    string otherwise. A name that has no table yet starts with a copy of `default`'s, with its overrides. An
    override of a sandbox's `image` or `build` replaces the other one. A relative `build` path is read from the settings
    file's folder.

    An unknown key, a wrong type, a number outside its field's limit, a sandbox with both `image` and `build`, a
    `pass_env` in `agent.default`, a provider that does not exist, or bad TOML raises `SettingsError` naming the key and
    the file, or `--set` for an override.
    """
    overrides = overrides or {}
    tables = _read_file(path) if path else {}
    registered, file = _registered()
    folder = (path.parent if path else folder).absolute()  # A step may change the current folder later.
    source = str(path) if path else "--set"
    settings = _to_settings(tables, source, folder)
    # `default` goes first, because a name without a table starts with a copy of it.
    for key in sorted(overrides, key=lambda key: key.split(".")[1:2] != [DEFAULT]):
        _override(tables, key, overrides[key], registered)
        # An image and a build replace each other, unless both are overridden, which is a mistake.
        match key.split("."):
            case ["sandbox", name, "image"] if f"sandbox.{name}.build" not in overrides:
                tables["sandbox"][name].pop("build", None)
            case ["sandbox", name, "build"] if f"sandbox.{name}.image" not in overrides:
                tables["sandbox"][name].pop("image", None)
        # What came before was fine, so a mistake found here is in this override.
        settings = _to_settings(tables, "--set", folder)
    # Only now, because an override can choose another provider than one that this machine does not have.
    known = {alias: (each, file) for alias, each in _to_providers({"provider": registered}, file).items()}
    known |= {alias: (each, source) for alias, each in settings.providers.items()}
    return replace(settings, providers=_used_providers(settings, known))


def registered_providers() -> dict[str, ProviderSettings]:
    """The providers that every run on this machine can use, by their alias: the built-in ones, and those in the file of
    this machine. Raise `SettingsError` for a mistake in that file."""
    tables, file = _registered()
    return {alias: _completed(each, file) for alias, each in _to_providers({"provider": tables}, file).items()}


def misspelt(path: Path, overrides: Iterable[str]) -> list[tuple[str, str]]:
    """The tables that `overrides` add to the file, such as `agent.writter`, each with the one that was probably meant.
    A new table changes nothing for the old one, and nobody would notice."""
    tables = _read_file(path) if path.exists() else {}
    found = []
    for kind, name in dict.fromkeys(tuple(key.split(".")[:2]) for key in overrides if key.count(".") > 1):
        known = {*tables.get(kind, {}), *(_registered()[0] if kind == "provider" else [DEFAULT])}
        if kind in _NAMED and name not in known and (meant := misspelling_of(name, known)):
            found.append((f"{kind}.{name}", f"{kind}.{meant}"))
    return found


def built_in(kind: str) -> Collection[str]:
    """The names of minicomb's own plug-ins. `kind` is `harness`, `provider` or `sandbox`."""
    return _BUILT_IN[kind].keys()


def load_plugin(kind: str, use: str, options: Mapping[str, Any]) -> Any:
    """Make the plug-in that `use` names. `kind` is `harness`, `provider` or `sandbox`.

    Raise `SettingsError` when the name is unknown, listing the built-in names, when the options do not fit, or when the
    plug-in cannot be imported or made. The error never shows the option `key`.
    """
    built_in = _BUILT_IN[kind]
    module, colon, attribute = built_in.get(use, use).partition(":")
    if not colon:
        names = ", ".join(built_in)
        raise SettingsError(f'{kind} "{use}": no such plug-in; use {names}, or your own as package.module:attribute')
    try:
        plugin = getattr(importlib.import_module(module), attribute)
        _check_options(plugin, options)
        return plugin(**options)
    except Exception as error:
        problem = str(error) if isinstance(error, SettingsError) else f"{type(error).__name__}: {error}"
        if isinstance(error, ImportError) and use in _EXTRAS:
            # Not the name alone: minicomb is not on PyPI, where that name could be anybody's package.
            source = f"git+https://github.com/listar2000/minicomb@{SOURCE}"
            problem += f'; it needs the extra "{use}": install "minicomb[{use}] @ {source}"'
        key = str(options.get("key") or "").strip()
        if key:
            problem = problem.replace(key, "[secret]")
        # A traceback also prints the cause, which may show the key.
        raise SettingsError(f'{kind} "{use}": {problem}') from (None if key else error)


def _look_up[T: (AgentSettings, LLMSettings, DeciderSettings, SandboxSettings)](
    kind: str, name: str, tables: Mapping[str, T]
) -> T:
    if name in tables:
        return tables[name]
    if DEFAULT in tables:
        return replace(tables[DEFAULT], name=name)
    if name == DEFAULT:
        raise SettingsError(f"the settings have no [{kind}.{DEFAULT}]")
    raise SettingsError(f"the settings have no [{kind}.{name}] and no [{kind}.{DEFAULT}]; add one of them")


def _with_model[T: (AgentSettings, LLMSettings, DeciderSettings)](kind: str, table: T) -> T:
    if not table.model:
        raise SettingsError(f'{kind}.{table.name} has no model; add one, such as model = "{BUILT_IN[0]}:company/model"')
    return table


def _read_file(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as file:
            return tomllib.load(file)
    except OSError as error:
        raise SettingsError(f"{path}: {error.strerror}") from error
    except ValueError as error:  # Not TOML, or not even UTF-8.
        raise SettingsError(f"{path}: this is not valid TOML: {error}") from error


def _registered() -> tuple[dict[str, Any], str]:
    """The table of each provider that this machine has, checked, and the file that they are from."""
    file = home() / "providers.toml"
    tables = _read_file(file) if file.exists() else {}
    for key, table in tables.items():
        if key != "provider":
            raise SettingsError(
                f'{file}: this file has only providers, such as [provider.{BUILT_IN[0]}]; "{key}" belongs in the '
                "minicomb.toml of a run"
            )
        _check_type(table, (dict,), f"{file}: {key}")
    _to_providers(tables, str(file))
    return {**{alias: {} for alias in BUILT_IN}, **tables.get("provider", {})}, str(file)


def _used_providers(
    settings: Settings, known: Mapping[str, tuple[ProviderSettings, str]]
) -> dict[str, ProviderSettings]:
    """Those that an agent, an LLM or a decider uses, `completed`. `known` has each provider with the file that it
    is from."""
    used = {}
    for kind, tables in (("agent", settings.agents), ("llm", settings.llms), ("decider", settings.deciders)):
        for name, table in tables.items():
            if table.provider and table.provider not in known:
                raise SettingsError(f"{kind}.{name}.model: {_unknown_provider(table.provider, known)}")
            if table.provider:
                used[table.provider] = _completed(*known[table.provider])
    return used


def _completed(provider: ProviderSettings, source: str) -> ProviderSettings:
    try:
        return provider.completed()
    except SettingsError as error:
        raise SettingsError(f"{source}: {error}") from None


def _unknown_provider(alias: str, known: Collection[str]) -> str:
    if meant := misspelling_of(alias, known):
        return f'there is no provider "{alias}"; did you mean "{meant}"?'
    return (
        f'there is no provider "{alias}" here, only {", ".join(known)}. If it is a service at an address, add it to '
        f"this machine:\n\n  minicomb providers add {alias} --url URL"
    )


def _override(tables: dict[str, Any], key: str, value: str, registered: Mapping[str, Any]) -> None:
    """Put `value` at the dotted `key`. A part that is not a table becomes one."""
    *parents, last = key.split(".")
    if len(parents) > 1 and parents[0] in _NAMED:
        named = tables.setdefault(parents[0], {})
        # Services share nothing, so none gets the keys or the options of another.
        copied = {"provider": registered.get(parents[1], {}), "service": {}}.get(parents[0], named.get(DEFAULT, {}))
        named.setdefault(parents[1], deepcopy(copied))
    table = tables
    for part in parents:
        if not isinstance(table.get(part), dict):
            table[part] = {}
        table = table[part]
    try:
        table[last] = tomllib.loads(f"value = {value}")["value"]
    except tomllib.TOMLDecodeError:
        table[last] = value


def _to_settings(tables: Mapping[str, Any], source: str, folder: Path) -> Settings:
    """Check what TOML gave against the dataclasses above. `source` is where a mistake is.

    An error shows the type of a wrong value and never the value, because it could be a key in the wrong place.
    """
    for key, table in tables.items():
        if key not in _TABLES:
            of_run = key in {each.name for each in fields(RunSettings)}
            meant = f'did you mean "run.{key}"?' if of_run else instead(key, _TABLES)
            raise SettingsError(f'{source}: no such table "{key}"; {meant}')
        _check_type(table, (dict,), f"{source}: {key}")

    def one[T](kind: type[T], key: str) -> T:
        return kind(**_fields(kind, tables.get(key, {}), f"{source}: {key}", folder))

    sandboxes = _each(SandboxSettings, tables, "sandbox", source, folder)
    for name, table in tables.get("sandbox", {}).items():
        if "build" in table:
            if "image" in table:
                raise SettingsError(f"{source}: sandbox.{name}: it has both image and build; choose one")
            sandboxes[name] = replace(sandboxes[name], image=None)
    agents = _each(AgentSettings, tables, "agent", source, folder)
    llms = _each(LLMSettings, tables, "llm", source, folder)
    deciders = _each(DeciderSettings, tables, "decider", source, folder)
    for name, agent in agents.items():
        _check_variables(agent.pass_env, f"{source}: agent.{name}.pass_env")
        _check_variables(agent.env, f"{source}: agent.{name}.env")
        for variable, value in agent.env.items():
            _check_type(value, (str,), f"{source}: agent.{name}.env.{variable}")
        if name == DEFAULT and agent.pass_env:  # An agent that is added later would get the keys unnoticed.
            raise SettingsError(
                f"{source}: agent.{name}.pass_env: keys go only to an agent that the settings name; give that agent a "
                "table of its own, such as [agent.writer], with pass_env in it"
            )
    services = _each(ServiceSettings, tables, "service", source, folder)
    for name, service in services.items():
        _check_variables(service.pass_env, f"{source}: service.{name}.pass_env")
        if "env" in service.options:  # The record keeps the options as they are, and this could be a key.
            raise SettingsError(f"{source}: service.{name}.options.env: name the variables in its pass_env instead")
    return Settings(
        run=one(RunSettings, "run"),
        agents={name: _with_alias(agent, f"{source}: agent.{name}") for name, agent in agents.items()},
        llms={name: _with_alias(llm, f"{source}: llm.{name}") for name, llm in llms.items()},
        deciders={name: _with_alias(decider, f"{source}: decider.{name}") for name, decider in deciders.items()},
        providers=_to_providers(tables, source),
        sandboxes=sandboxes,
        services=services,
        pipeline=tables.get("pipeline", {}),
    )


def _each[T](kind: type[T], tables: Mapping[str, Any], key: str, source: str, folder: Path) -> dict[str, T]:
    made = {}
    for name, table in tables.get(key, {}).items():
        where = f"{source}: {key}.{name}"
        if not isinstance(table, dict):
            such_as = BUILT_IN[0] if key == "provider" else DEFAULT
            raise SettingsError(f"{where}: expected a table such as [{key}.{such_as}], for one {key}")
        made[name] = kind(**{"name": name, **_fields(kind, table, where, folder)})
    return made


def _to_providers(tables: Mapping[str, Any], source: str) -> dict[str, ProviderSettings]:
    """The providers in `tables`, before they are `completed`."""
    providers = _each(ProviderSettings, tables, "provider", source, Path())
    for alias, provider in providers.items():
        if not is_alias(alias):
            raise SettingsError(f"{source}: provider: an alias has only letters, digits, - and _")
        # Other errors show this name. A key pasted here by mistake is caught only if it has a character that a name
        # cannot have, such as a hyphen.
        if provider.key_env is not None and not provider.key_env.isidentifier():
            raise SettingsError(f"{source}: provider.{alias}.key_env: expected the name of an environment variable")
    return providers


def _with_alias[T: (AgentSettings, LLMSettings, DeciderSettings)](table: T, where: str) -> T:
    """`table` with its `model` split into the alias of the provider and the model's ID. The ID can have a colon too."""
    alias, _, model = table.model.partition(":")
    if table.model and not (model and is_alias(alias)):
        raise SettingsError(
            f"{where}.model: it does not say which provider has the model; put its alias in front, such as "
            f'"{BUILT_IN[0]}:company/model"'
        )
    return replace(table, provider=alias, model=model)


def _check_variables(names: Collection[Any], where: str) -> None:
    if not all(isinstance(name, str) and name.isidentifier() for name in names):
        raise SettingsError(f"{where}: expected the names of environment variables")


def _fields(kind: type, table: Mapping[str, Any], where: str, folder: Path) -> dict[str, Any]:
    """The arguments for the dataclass `kind`, after checking `table` against its fields: the keys, types and limits."""
    limits = {each.name: each.metadata for each in fields(kind)}  # ty: ignore[invalid-argument-type]
    types = get_type_hints(kind)
    types.pop("name", None)  # It is in the table's header, so it is not a key.
    in_model = types.pop("provider", None)
    arguments = {}
    for key, value in table.items():
        if key == "provider" and in_model:
            raise SettingsError(
                f'{where}: no such key "provider"; its alias goes in front of the model, such as '
                f'model = "{BUILT_IN[0]}:company/model"'
            )
        if key not in types:
            raise SettingsError(f'{where}: no such key "{key}"; {instead(key, types)}')
        wanted = get_args(types[key]) if isinstance(types[key], UnionType) else (types[key],)
        _check_type(value, [accepted for part in wanted for accepted in _FROM_TOML[part]], f"{where}.{key}")
        for limit, number in limits[key].items():
            if not _LIMITS[limit](value, number):
                raise SettingsError(f"{where}.{key}: must be {limit} {number}")
        arguments[key] = folder / value if Path in wanted else value
    return arguments


def made_of(kind: Any, table: Mapping[str, Any], where: str) -> Any:
    """`table` as an object of the dataclass `kind`, or as it is if `kind` is `dict[str, Any]`."""
    if not is_dataclass(kind):
        return dict(table)
    types, known = get_type_hints(kind), {each.name: each for each in fields(kind) if each.init}
    for name, value in table.items():
        if name not in known:
            raise SettingsError(f'{where}: no such key "{name}"; {instead(name, known)}')
        _check_option(value, types[name], f"{where}.{name}")
    for name, each in known.items():
        if name not in table and each.default is MISSING and each.default_factory is MISSING:
            raise SettingsError(f"{where}: {name} is missing")
    return kind(**table)


def _check_option(value: Any, kind: Any, where: str) -> None:
    """Check a value from TOML against a type that somebody else wrote."""
    of, inner = get_origin(kind) or kind, get_args(kind)
    if of in (Union, UnionType) and len(some := [each for each in inner if each is not NoneType]) == 1:
        return _check_option(value, some[0], where)
    if of is Any:
        return
    if of in (str, bool, int, float):
        return _check_type(value, _FROM_TOML[of], where)
    if of in (list, Sequence):
        _check_type(value, (list,), where)
        for n, each in enumerate(value):
            _check_option(each, inner[0] if inner else Any, f"{where}[{n}]")
    elif of in (dict, Mapping) and inner[:1] in ((), (str,), (Any,)):
        _check_type(value, (dict,), where)
        for name, each in value.items():
            _check_option(each, inner[1] if inner else Any, f"{where}.{name}")
    else:
        raise SettingsError(
            f"{where}: minicomb cannot check this type; use str, bool, int, float, Any, list or dict in the class, "
            "and str for the keys of a dict"
        )


def _check_type(value: Any, accepted: Collection[type], where: str) -> None:
    # Not `isinstance`, for which true is a whole number.
    if type(value) not in accepted:
        expected = " or ".join(_IN_WORDS[type_] for type_ in accepted)
        raise SettingsError(f"{where}: expected {expected}, not {_IN_WORDS.get(type(value), 'a date or time')}")


def _check_options(plugin: Callable[..., Any], options: Mapping[str, Any]) -> None:
    """Find a misspelt option before Python does, because its error does not say what would work."""
    parameters = inspect.signature(plugin).parameters
    if any(parameter.kind is parameter.VAR_KEYWORD for parameter in parameters.values()):
        return
    for name in options:
        if name not in parameters:
            raise SettingsError(f'no such option "{name}"; {instead(name, parameters)}')
