"""The command line. See docs/cli.md."""

from __future__ import annotations

import sys
from collections.abc import Sequence

from minicomb._display import render as render


def main(arguments: Sequence[str]) -> int:
    """Run a command and return its exit code, which docs/cli.md explains."""
    raise NotImplementedError


def entry() -> None:
    sys.exit(main(sys.argv[1:]))
