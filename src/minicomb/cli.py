"""The command line. See docs/cli.md."""

from __future__ import annotations

import sys
from collections.abc import Sequence

from rich.console import RenderableType

from minicomb.events import RunState


def main(arguments: Sequence[str]) -> int:
    """Run a command and return its exit code, which docs/cli.md explains."""
    raise NotImplementedError


def render(state: RunState, *, now: float) -> RenderableType:
    """Draw the state of a run. It reads nothing else, so `run`, `watch` and `show` all look the same."""
    raise NotImplementedError


def entry() -> None:
    sys.exit(main(sys.argv[1:]))
