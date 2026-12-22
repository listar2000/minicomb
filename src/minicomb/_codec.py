"""Values as JSON, for comparing and saving them."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from minicomb.workspace import Workspace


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
    """
    raise NotImplementedError


def decode(encoded: Any, load: Callable[[str], Workspace]) -> Any:
    """The value that `encode` got. `load` returns the files that `save` kept under a name.

    Fields and attributes are set without calling `__init__`. Raise `LookupError` when a class or a function is not in
    the code any more.
    """
    raise NotImplementedError


def source_of(function: Callable[..., Any]) -> str:
    """The source of a step's or a check's function, to notice when it changes.

    Get it when the step or check is made and keep it as an attribute, because someone may edit the file during a run.
    """
    raise NotImplementedError


def fingerprint(ws: Workspace) -> dict[str, str]:
    """A text for each file and each link, by name. It differs when the content, the executable bit or the target of
    the link does."""
    raise NotImplementedError
