# Working on minicomb

For everyone who changes this repository, agents and people alike.

Minicomb should stay small enough to read in an afternoon. A good change makes it do more for a pipeline author, or makes it simpler. The best change does both.

Know what we are building: pipelines of agents, their checks, and what an item's files were after each reply. For anything else that is easy to get wrong, such as separating or ending processes, [use what is proven, or remove the need](docs/dev/style.md#build-only-what-is-ours).

## Before you start

1. Read the [glossary](docs/glossary.md). Use its words everywhere: code, commits, pull requests, and when you talk to people.
2. Read [how the code is organised](docs/dev/architecture.md) and the [style guide](docs/dev/style.md).
3. Read [testing](docs/dev/testing.md) before you write a test, and [writing](docs/dev/writing.md) before you write docs, comments or a pull request.

The specification is the docstrings in `src/minicomb`, the user guides in `docs/`, and the core suite. If they disagree or leave a question open, say so in your pull request. Do not settle it silently.

## Commands

| Command | What it does |
| --- | --- |
| `uv sync --all-extras` | Install everything. |
| `uv run pytest tests/core/test_loops.py` | Run the tests you are working on. |
| `uv run pytest -n auto tests/core tests/unit` | Run all tests that need no key. |
| `uv run pre-commit run --all-files` | Format, lint and check types, as CI does. |
| `uv run pre-commit install` | Do the same before each commit. Run it once, in the main clone and not in a worktree. |

Live tests in `tests/live` spend real money. Run them within the budget of the approved [proposal](docs/dev/review.md#the-proposal).

## Rules

- **This repository is public.** Anyone can read a pushed branch, commit message or pull request at once. Never mention a private project or company in it.
- **Never commit or print a key.** Keys live in `.env`, which Git ignores. You may look at its variable names, not its values.
- **Turn a bug into a rule.** When you fix a bug, ask whether a tool could have caught its pattern, here and in similar code. If so, add the rule in the same pull request. [Style](docs/dev/style.md#rules-that-a-tool-checks) says where.
- **Build what an approved proposal says.** The maintainer approves the [proposal](docs/dev/review.md#the-proposal), and after that nothing waits for them.
- **Work on a branch, one change in each pull request.** [Review](docs/dev/review.md) says how a change gets from there to `main`.

## Guides

- [Architecture](docs/dev/architecture.md): where code goes, and what may depend on what.
- [Style](docs/dev/style.md): how we write code.
- [Testing](docs/dev/testing.md): the three suites, and when a test is worth having.
- [Writing](docs/dev/writing.md): docs, comments, commit messages.
- [Review](docs/dev/review.md): pull requests, the independent reviewer, and merging.
