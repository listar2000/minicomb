#!/bin/bash
# `scripts/release.sh 0.3.0` makes all changes of a release: the version, the README's install command, and the notes from
# docs/releases/next/. Commit the result alone, as CI makes it again and compares. Merging it publishes the release.
set -euo pipefail
cd "$(dirname "$0")/.."

uv version --quiet --no-sync "$1"
sed -i.old "s|\(listar2000/minicomb@\)[^\"]*\"|\1v$1\"|" README.md
rm README.md.old  # The sed of a Mac needs a name for it.
rm -f docs/releases/v*.md
uv run --quiet towncrier build --yes --version "$1"
