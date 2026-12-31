---
name: writing-docs
description: Change what people read about minicomb. Use it before you edit a guide, a README or the docstring of a public call, also for a small fix.
---

# Writing docs

The rules, and the home of each fact, are in `contributing/writing.md`. Read its first part and "Docs".

1. Say in one sentence what a reader will do differently, rely on, pay or risk because of your change. If there is nothing, leave the docs alone. The commit message tells what you fixed.
2. Find where the fact stands: `git grep` its words in `docs/`, `contributing/`, `examples/` and the docstrings in `src/`.
3. Correct it there, in the sentence that is wrong. If the change makes a sentence needless, delete it. Where other pages say the same, put a link or nothing.
4. Read the whole page as someone who never heard of your change. No sentence may sound added.
5. After a docstring, run `uv run python scripts/api_pages.py`.
6. Commit, and compare the length: `BODY= python3 scripts/check_description.py $(git merge-base HEAD origin/main)` prints how many words the docs gained. On top of another pull request, name its branch in place of `main`. If the docs grew without a new feature or a fact that readers need, cut something that the page can do without.

A new page needs a reader whom no other page serves. Where it goes, and which index lists it, is in `contributing/architecture.md`.
