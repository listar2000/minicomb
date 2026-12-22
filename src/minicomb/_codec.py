"""Values as JSON, for comparing and saving them."""

from __future__ import annotations

import functools
import importlib
import inspect
import operator
import os
from collections.abc import Callable, Mapping
from dataclasses import fields, is_dataclass
from pathlib import Path, PurePath
from types import FunctionType
from typing import Any

from minicomb.workspace import Workspace, files_and_links

# What is not JSON becomes an object with one of the `$` keys below. A mapping that has such a key itself, perhaps from
# a file that an agent wrote, goes into a `$mapping`, so that it can never pass for one of ours.


def encode(value: Any, save: Callable[[Workspace], str]) -> Any:
    """`value` as JSON. It may be made of:

    - JSON values, tuples, and mappings whose keys are text;
    - workspaces, whose files `save` keeps under the name it returns;
    - paths, but not the files there;
    - dataclasses, such as an `Agent`, by their fields;
    - checks, which means anything with a `judge` method, by their attributes. One whose class is not minicomb's own
      also counts as changed when the source of its class changes;
    - functions, by module and name.

    Raise `TypeError` for anything else, and name its type.

    Compare two results as JSON text with sorted keys, because Python says that `1 == True`.
    """

    def each(items: Mapping[str, Any]) -> dict[str, Any]:
        return {name: encode(item, save) for name, item in items.items()}

    if value is None or type(value) in (bool, int, float, str):
        return value
    if type(value) is list:
        return [encode(item, save) for item in value]
    if type(value) is tuple:
        return {"$tuple": [encode(item, save) for item in value]}
    if isinstance(value, Workspace):
        return {"$workspace": save(value)}
    if isinstance(value, PurePath):
        return {"$path": str(value)}
    if isinstance(value, FunctionType):
        return {"$function": _reference(value)}
    if callable(getattr(type(value), "judge", None)):
        encoded = {"$object": _reference(type(value)), "attributes": each(_attributes(value))}
        if type(value).__module__.split(".")[0] != "minicomb":
            encoded["source"] = _source_of_class(type(value))
        return encoded
    if is_dataclass(value) and not isinstance(value, type):
        attributes = {field.name: getattr(value, field.name) for field in fields(value)}
        return {"$object": _reference(type(value)), "attributes": each(attributes)}
    if isinstance(value, Mapping):
        for key in value:
            if type(key) is not str:
                raise TypeError(f"minicomb cannot save a mapping with a key of type {type(key).__name__}; use text")
        return {"$mapping": each(value)} if any(key.startswith("$") for key in value) else each(value)
    raise TypeError(
        f"minicomb cannot save a value of type {type(value).__name__}; use JSON values, tuples, workspaces, paths, "
        "dataclasses, agents, LLMs, checks or functions"
    )


def decode(encoded: Any, load: Callable[[str], Workspace]) -> Any:
    """The value that `encode` got. `load` returns the files that `save` kept under a name.

    Fields and attributes are set without calling `__init__`. Raise `LookupError` when a class or a function is not in
    the code any more.
    """

    def each(items: Mapping[str, Any]) -> dict[str, Any]:
        return {name: decode(item, load) for name, item in items.items()}

    match encoded:
        case list():
            return [decode(item, load) for item in encoded]
        case {"$tuple": items}:
            return tuple(decode(item, load) for item in items)
        case {"$workspace": name}:
            return load(name)
        case {"$path": path}:
            return Path(path)
        case {"$function": reference}:
            # Under the function's name is what its decorator made of it, such as a `Check`.
            return _find(reference, inspect.isfunction)
        case {"$object": reference, "attributes": attributes}:
            value = object.__new__(_find(reference, inspect.isclass))
            for name, attribute in each(attributes).items():
                object.__setattr__(value, name, attribute)  # The class may be frozen.
            return value
        case {"$mapping": items}:
            return each(items)
        case dict():
            return each(encoded)
    return encoded


def source_of(function: Callable[..., Any]) -> str:
    """The source of a step's or a check's function, to notice when it changes.

    Get it when the step or check is made and keep it as an attribute, because someone may edit the file during a run.
    """
    return inspect.getsource(function)


_source_of_class = functools.cache(source_of)
"""The same for a class, which keeps no such attribute. It is read once, at the first call."""


def fingerprint(ws: Workspace) -> dict[str, str]:
    """A text for each file and each link, by name. It differs when the content, the executable bit or the target of
    the link does."""
    texts = ws.hashes()
    folder = ws.path
    for name in files_and_links(folder):
        path = folder / name
        if path.is_symlink():
            texts[name] = f"link to {os.readlink(path)}"
        elif path.stat().st_mode & 0o111:
            texts[name] += " executable"
    return texts


def _reference(definition: FunctionType | type) -> str:
    return f"{definition.__module__}:{definition.__qualname__}"


def _find(reference: str, fits: Callable[[Any], bool]) -> Any:
    module, _, name = reference.partition(":")
    try:
        found = inspect.unwrap(operator.attrgetter(name)(importlib.import_module(module)), stop=fits)
    except (ImportError, AttributeError) as error:
        raise LookupError(f"{reference} is not in the code any more") from error
    if not fits(found):
        raise LookupError(f"{reference} is something else now")
    return found


def _attributes(value: object) -> dict[str, Any]:
    """The attributes of an object, whether or not its class has `__slots__`."""
    state: Any = object.__getstate__(value) or {}
    if isinstance(state, tuple):
        state = {**(state[0] or {}), **state[1]}
    return state
