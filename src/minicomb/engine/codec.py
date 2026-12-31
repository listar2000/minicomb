"""Values as JSON, for comparing and saving them."""

from __future__ import annotations

import functools
import importlib
import inspect
import operator
from collections.abc import Callable
from contextlib import suppress
from dataclasses import fields, is_dataclass
from pathlib import Path
from types import FunctionType
from typing import Any

from minicomb.errors import Reject
from minicomb.workspace import Version, Workspace

# What is not JSON becomes an object with one of the `$` keys below. A dictionary that has such a key itself, perhaps
# from a file that an agent wrote, goes into a `$dict`, so that it can never pass for one of ours.


def encode(value: Any, save: Callable[[Version], Any], locate: Callable[[Path], Any] = str) -> Any:
    """`value` as JSON. It may be made of:

    - JSON values, which includes dictionaries whose keys are text, and tuples;
    - versions of a workspace, for which `save` returns JSON;
    - paths, but not the files there, for which `locate` returns JSON;
    - dataclasses, such as an `Agent` or an `LLM`, by their fields;
    - checks, which means anything with a `judge` method, by their attributes. One whose class is not minicomb's own
      also counts as changed when the source of its class changes, or of one that this inherits from;
    - functions, by module, name and source, and by their defaults and what they take from the function around them. Of
      the function that `@check` got, only the source counts, because it may take anything.

    Raise `TypeError` for anything else, and for what `decode` would give back as something else, such as an enum. The
    error says where in the value it is.

    Compare two results as JSON text with sorted keys, because Python says that `1 == True`.
    """
    try:
        return _encode(value, save, locate, "value")
    except RecursionError:
        raise TypeError("minicomb cannot save a value that contains itself or is nested this deeply") from None


def _encode(value: Any, save: Callable[[Version], Any], locate: Callable[[Path], Any], place: str) -> Any:
    kind = type(value)
    if value is None or kind in (bool, int, float, str):
        return value
    if kind in (list, tuple):
        items = [_encode(item, save, locate, f"{place}[{number}]") for number, item in enumerate(value)]
        return items if kind is list else {"$tuple": items}
    if kind is dict:
        for key in value:
            if type(key) is not str:
                raise TypeError(f"minicomb cannot save {place}, because its key {key!r} is not text")
        encoded = {key: _encode(item, save, locate, f"{place}[{key!r}]") for key, item in value.items()}
        return {"$dict": encoded} if any(key.startswith("$") for key in value) else encoded
    if kind is Version:
        return {"$version": save(value)}
    if kind is Workspace:
        raise TypeError(f"minicomb cannot save {place}, because a workspace can still change. Use its `version`.")
    if kind is type(Path()):
        return {"$path": locate(value)}
    if kind is FunctionType:
        held = {name: _encode(item, save, locate, f"{place}: {name}") for name, item in _held_by(value).items()}
        return {**_encode_function(value, place), "holds": held}
    if _comes_back(kind):
        attributes = _attributes(value)
        extra = attributes.keys() - {field.name for field in fields(kind)} if is_dataclass(kind) else set()
        if extra and not _is_check(kind):
            name = f"{place}.{min(extra)}"
            raise TypeError(
                f"minicomb cannot save {place}, because {name} is not a field of {kind.__name__}. Make it one."
            )
        encoded = {
            name: _encode_function(item, f"{place}.{name}")
            if type(item) is FunctionType and _is_check(kind) and _is_ours(kind)
            else _encode(item, save, locate, f"{place}.{name}")
            for name, item in attributes.items()
        }
        return {"$object": _name_of(kind), "shape": _shape(kind), "attributes": encoded}
    if is_dataclass(kind) or _is_check(kind):
        raise TypeError(
            f"minicomb cannot save {place}, because {kind.__name__} has a `__new__` of its own, as an enum, an "
            "exception or a container has. Use a plain dataclass."
        )
    raise TypeError(
        f"minicomb cannot save {place}, of type {kind.__name__}. It saves JSON values, tuples, versions, paths, "
        "dataclasses, agents, LLMs, checks and functions. Use a list for a set, `.value` for an enum, and "
        "`.isoformat()` for a date."
    )


def _encode_function(function: FunctionType, place: str) -> dict[str, str]:
    try:
        return {"$function": _name_of(function), "source": source_of(function)}
    except OSError as error:
        raise TypeError(f"minicomb cannot save {place}, because its source is in no file") from error


def _held_by(function: FunctionType) -> dict[str, Any]:
    """The defaults of a function, and what it takes from the function around it, by name."""
    parameters = inspect.signature(function, follow_wrapped=False).parameters.values()
    held = {each.name: each.default for each in parameters if each.default is not each.empty}
    for name, cell in zip(function.__code__.co_freevars, function.__closure__ or (), strict=True):
        with suppress(ValueError):  # The function around it has not set this yet.
            if cell.cell_contents is not function:  # One that calls itself holds itself.
                held[name] = cell.cell_contents
    return held


def decode(encoded: Any, load: Callable[[Any], Version], find: Callable[[Any], Path] = Path) -> Any:
    """The value that `encode` got. `load` and `find` return the version and the path for which
    `save` and `locate` returned this JSON.

    Fields and attributes are set without calling `__init__`. An object that was in the value twice comes back as two.

    Raise `LookupError` when a class or a function cannot be found in the code by its name, as one that was defined
    inside a function, or when a class has changed so that the object does not fit it any more.
    """
    match encoded:
        case list():
            return [decode(item, load, find) for item in encoded]
        case {"$tuple": items}:
            return tuple(decode(items, load, find))
        case {"$version": saved}:
            return load(saved)
        case {"$path": path}:
            return find(path)
        case {"$function": name}:
            # Under the function's name is what its decorator made of it, such as a `Check`.
            return _find(name, inspect.isfunction)
        case {"$object": name, "shape": shape, "attributes": attributes}:
            kind = _find(name, _comes_back)
            if _shape(kind) != shape:
                raise LookupError(f"{name} has changed")
            value = object.__new__(kind)
            for attribute, item in attributes.items():
                object.__setattr__(value, attribute, decode(item, load, find))  # The class may be frozen.
            return value
        case {"$dict": items}:
            return {key: decode(item, load, find) for key, item in items.items()}
        case dict():
            return {key: decode(item, load, find) for key, item in encoded.items()}
    return encoded


def versions_in(value: Any) -> list[Version]:
    """The versions in a value. Raise `TypeError` when minicomb cannot save it."""
    found: list[Version] = []
    encode(value, found.append)
    return found


def encode_rejection(
    rejection: Reject, save: Callable[[Version], Any], locate: Callable[[Path], Any]
) -> tuple[str, Any]:
    """The name of its class, and its attributes as JSON. Raise `TypeError` for one that minicomb cannot save, or could
    not read back, as when its class was defined in a function."""
    kind, attributes = _name_of(type(rejection)), encode(vars(rejection), save, locate)
    try:
        if _find(kind, _is_rejection) is not type(rejection):
            raise LookupError(f"{kind} is another class")
    except LookupError as error:
        raise TypeError(f"minicomb cannot save this rejection: {error}") from error
    return kind, attributes


def decode_rejection(name: str, attributes: Any, load: Callable[[Any], Version], find: Callable[[Any], Path]) -> Reject:
    """What `encode_rejection` got. Raise `LookupError` as `decode` does."""
    kind = _find(name, _is_rejection)
    # Without `__init__`, because a pipeline's own class may take any arguments.
    rejection = kind.__new__(kind)
    vars(rejection).update(decode(attributes, load, find))
    rejection.args = (rejection.reason,)
    return rejection


def source_of(function: Callable[..., Any]) -> str:
    """The source of a step's or a check's function, to notice when it changes.

    Get it when the step or check is made and keep it as an attribute, because someone may edit the file during a run.
    It is read once for each `def` or `lambda` in the code, also when that makes a new function at every call.
    """
    function = inspect.unwrap(function)
    code = getattr(function, "__code__", function)
    # By identity, because Python calls two codes equal that differ only in a default.
    if id(code) not in _sources:
        _sources[id(code)] = code, inspect.getsource(code) + _place_in_line(code)
    return _sources[id(code)][1]


def sources_of(kind: type) -> list[str]:
    """The source of a class and of those that it inherits from."""
    return [source_of(kind), *(_source_or_name(base) for base in kind.__mro__[1:])]


def _place_in_line(code: Any) -> str:
    """Which part of its lines a `lambda` is, because there can be several of them in one line."""
    if getattr(code, "co_name", "") != "<lambda>":
        return ""
    lines = code.co_firstlineno
    spans = [(start - lines, end - lines, *columns) for start, end, *columns in code.co_positions() if start and end]
    return str(sorted({*spans}))


_sources: dict[int, tuple[Any, str]] = {}
"""What `source_of` has read, with the code itself, so that no other code gets the same `id`."""


def _name_of(definition: FunctionType | type) -> str:
    return f"{definition.__module__}:{definition.__qualname__}"


def _find(name: str, fits: Callable[[Any], bool]) -> Any:
    module, _, path = name.partition(":")
    try:
        found = inspect.unwrap(operator.attrgetter(path)(importlib.import_module(module)), stop=fits)
    except (ImportError, AttributeError) as error:
        raise LookupError(f"the code has no {name}") from error
    if not fits(found):
        raise LookupError(f"{name} is something else now")
    return found


def _is_check(kind: type) -> bool:
    return callable(getattr(kind, "judge", None))


def _is_rejection(kind: Any) -> bool:
    return isinstance(kind, type) and issubclass(kind, Reject)


def _comes_back(kind: Any) -> bool:
    """Whether this is a class whose objects can be made again from their attributes. An enum, an exception or a
    container holds more than those, and has a `__new__` of its own."""
    return isinstance(kind, type) and (is_dataclass(kind) or _is_check(kind)) and kind.__new__ is object.__new__


def _shape(kind: type) -> list[str] | None:
    """What must stay the same about a class for a saved object to fit it."""
    if _is_check(kind) and not _is_ours(kind):
        return sources_of(kind)
    return sorted(field.name for field in fields(kind)) if is_dataclass(kind) else None


def _source_or_name(kind: type) -> str:
    """Python's own classes, such as `Protocol`, and one that `type` made have no source to read."""
    try:
        return _name_of(kind) if _is_ours(kind) else source_of(kind)
    except (OSError, TypeError):
        return _name_of(kind)


def _is_ours(kind: type) -> bool:
    return kind.__module__.split(".")[0] == "minicomb"


def _attributes(value: object) -> dict[str, Any]:
    """The attributes of an object, whether or not its class has `__slots__`, but not what it can compute again or what
    `Box[int](1)` adds."""
    state: Any = object.__getstate__(value) or {}
    if isinstance(state, tuple):
        state = {**(state[0] or {}), **state[1]}
    return {
        name: item
        for name, item in state.items()
        if name != "__orig_class__" and not isinstance(getattr(type(value), name, None), functools.cached_property)
    }
