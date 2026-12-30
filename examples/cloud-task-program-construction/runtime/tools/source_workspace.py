"""Rehydrate pinned source outside the artifact."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from acquisition import publish


def pinned_seed(artifact: Path) -> dict:
    seed = json.loads((artifact / "seed.json").read_text())
    provenance = json.loads((artifact / "provenance.json").read_text())
    if any(provenance.get(key) != value for key, value in seed.items()):
        raise ValueError("source provenance differs from the pinned seed")
    checksum = provenance.get("source_archive_sha256", "")
    if len(checksum) != 64 or any(c not in "0123456789abcdef" for c in checksum):
        raise ValueError("source provenance has no valid archive checksum")
    return {**seed, "source_sha256": checksum}


def hydrate(artifact: Path, workspace: Path) -> None:
    # Source and build state must never become part of the artifact.
    workspace = workspace.resolve()
    if workspace.is_relative_to(artifact.resolve()):
        raise ValueError("source workspace must be on sandbox-local disk outside the artifact")
    publish(pinned_seed(artifact), workspace, user_agent="program-construction/1")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path)
    parser.add_argument("workspace", type=Path)
    args = parser.parse_args()
    hydrate(args.artifact, args.workspace)


if __name__ == "__main__":
    main()
