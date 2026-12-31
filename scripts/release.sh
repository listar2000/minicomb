#!/bin/bash
# `scripts/release.sh 0.3.0` makes and stages all changes of a release: the version, the README's install command, and the
# notes from docs/releases/next/. Commit the result alone, as CI makes it again and compares. Merging it publishes it.
set -euo pipefail
cd "$(dirname "$0")/.."

number='(0|[1-9][0-9]*)'
if [[ ! "${1-}" =~ ^$number\.$number\.$number$ ]]; then
  echo "Give the version of the release as three numbers, such as 0.3.0."
  exit 1
fi
there=$(git ls-remote origin "refs/tags/v$1")
if [[ -n "$there" ]]; then
  echo "v$1 is already released."
  exit 1
fi
for notes in docs/releases/v*.md; do
  last=$(basename "$notes" .md)
  there=$(git ls-remote origin "refs/tags/$last")
  if [[ -z "$there" ]]; then
    echo "$last is not published yet, and its notes would be lost. See why its Release run on main failed."
    exit 1
  fi
done
changes=$(git status --porcelain -uall && git status --porcelain -uall --ignored -- README.md.old docs/releases)
if [[ -n "$changes" ]]; then
  echo "Commit or remove your own changes first, because this deletes and stages files. See git status --ignored."
  exit 1
fi

uv version --quiet --no-sync "$1"
sed -i.old "s|\(listar2000/minicomb@\)[^\"]*\"|\1v$1\"|" README.md
rm README.md.old  # The sed of a Mac needs a name for it.
rm -f docs/releases/v*.md
uv run --quiet towncrier build --yes --version "$1"
git add --all
