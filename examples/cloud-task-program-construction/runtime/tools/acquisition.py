"""Validate and stage pinned reference archives using bounded-memory local file I/O."""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path, PurePosixPath


def is_attribution(path: str | PurePosixPath) -> bool:
    return any(
        part.upper() == "LEGAL"
        or part.upper().startswith(
            (
                "LICENSE",
                "LICENCE",
                "NOTICE",
                "COPYING",
                "COPYRIGHT",
                "ATTRIBUTION",
                "AUTHORS",
                "THIRD_PARTY_NOTICES",
                "THIRD-PARTY-NOTICES",
            )
        )
        for part in PurePosixPath(path).parts
    )


@contextmanager
def download(url: str, *, user_agent="program-construction/1"):
    if urllib.parse.urlsplit(url).scheme not in {"http", "https"}:
        raise ValueError("reference archives must use HTTP or HTTPS")
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with tempfile.TemporaryFile() as archive:
        with urllib.request.urlopen(request, timeout=120) as response:
            shutil.copyfileobj(response, archive)
        archive.seek(0)
        checksum = hashlib.file_digest(archive, "sha256").hexdigest()
        archive.seek(0)
        yield archive, checksum


def acquire(seed: dict, root: Path, *, user_agent="program-construction/1") -> None:
    for name in seed.get("docs", []):
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("upstream documentation path must stay within the source tree")
    if seed.get("archive"):
        with download(seed["archive"], user_agent=user_agent) as (archive, checksum):
            if checksum != seed["archive_sha256"]:
                raise ValueError("upstream release archive checksum mismatch")
            with tarfile.open(fileobj=archive) as bundle:
                member = next(item for item in bundle if item.isfile() and item.name.lstrip("./") == seed["binary"])
                (root / "release").mkdir()
                executable = root / "release/program"
                with bundle.extractfile(member) as source, executable.open("wb") as target:
                    shutil.copyfileobj(source, target)
            with executable.open("rb") as binary:
                if hashlib.file_digest(binary, "sha256").hexdigest() != seed["binary_sha256"]:
                    raise ValueError("upstream executable checksum mismatch")
            executable.chmod(0o755)
    notices = set()
    with download(
        seed.get("source_archive", f"{seed['repository']}/archive/{seed['commit']}.tar.gz"), user_agent=user_agent
    ) as (source, checksum):
        if seed.get("source_sha256") and checksum != seed["source_sha256"]:
            raise ValueError("source archive checksum mismatch")
        with tarfile.open(fileobj=source) as bundle:
            for member in bundle:
                relative = PurePosixPath(*PurePosixPath(member.name).parts[1:])
                if not member.isfile() or not relative.parts or ".." in relative.parts or relative.parts[0] == ".git":
                    continue
                target = root / "source" / str(relative)
                target.parent.mkdir(parents=True, exist_ok=True)
                with bundle.extractfile(member) as content, target.open("wb") as output:
                    shutil.copyfileobj(content, output)
                target.chmod(0o755 if member.mode & 0o111 else 0o644)
                if is_attribution(relative):
                    notices.add(relative)
    legal = root / "legal"
    legal.mkdir()
    for name in sorted(notices):
        target = legal / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / "source" / name, target)
    docs = root / "upstream-docs"
    docs.mkdir()
    for name in seed.get("docs", []):
        target = docs / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / "source" / name, target)
    (root / "provenance.json").write_text(json.dumps({**seed, "source_archive_sha256": checksum}, indent=2) + "\n")


def publish(seed: dict, root: Path, *, user_agent="program-construction/1") -> dict:
    """Validate completely before replacing acquired trees; roll back rename errors."""
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".acquisition-", dir=root) as temporary:
        workspace = Path(temporary)
        staged = workspace / "new"
        staged.mkdir()
        acquire(seed, staged, user_agent=user_agent)
        backup = workspace / "previous"
        backup.mkdir()
        installed, moved = [], []
        names = ("source", "release", "upstream-docs", "legal")
        try:
            for name in names:
                target = root / name
                if target.exists():
                    target.replace(backup / name)
                    moved.append(name)
                if (staged / name).exists():
                    (staged / name).replace(target)
                    installed.append(name)
            # An acquisition receipt is valid only once all its trees are published.
            (staged / "provenance.json").replace(root / "provenance.json")
        except BaseException:
            for name in reversed(installed):
                (root / name).replace(staged / name)
            for name in reversed(moved):
                (backup / name).replace(root / name)
            raise
    return {"status": "acquired", "provenance": "provenance.json"}


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path)
    parser.add_argument("--user-agent", default="program-construction/1")
    args = parser.parse_args()
    seed = json.loads((args.artifact / "seed.json").read_text())
    sys.stdout.write(json.dumps(publish(seed, args.artifact, user_agent=args.user_agent)) + "\n")


if __name__ == "__main__":
    main()
