# Writing

For docs, comments, commit messages, pull requests and release notes, and for messages to the people we work with.

Write the way you would explain it to a colleague who has not seen the code. Use ordinary words and whole sentences. Then cut what they don't need.

- **Use the [glossary](../docs/glossary.md)'s word for a concept, and only that word.** If you find two words for one thing, fix it. If a concept has no entry, add one.
- **Start with what the reader needs.** Open a page by saying what it covers and who it is for. Open a pull request with why the change is needed.
- **Describe what is, not how it came to be.** "Now", "no longer" and "instead of the old" mean nothing to a later reader. History belongs in the commit message.

A doc has one home for each fact. Link to it rather than repeating it. What happens while a pipeline runs, and what it means for a pipeline writer, belongs in [Under the hood](../docs/write/under-the-hood.md), without names from the code. What a single call takes, costs or refuses belongs in its docstring, and nowhere else: [the API reference](../docs/api/README.md) and `minicomb api` are made from it. What is special about one plug-in belongs on that plug-in's own page, so that a reader who uses another one never meets it.

## Titles, commits and pull requests

`<area>: <summary>`

The area is a module or folder, such as `agent`, `cli`, `docs` or `modal`. The summary starts with a lowercase verb in the imperative, has no final period, and the whole title is under 70 characters. For example: `agent: stop a loop when the same problems repeat`.

The body says why, and how the change meets that need, for a reader who has the diff. Two short paragraphs are usually enough. If it needs more, it may be two changes. A pull request is squashed into one commit, whose title is the pull request's title.

## Release notes

Write them with the change: one or two sentences in a file of their own, in [`releases/next/`](../releases/next/README.md). Say what is different for someone who uses minicomb, and what you did not try, if they should know. [A release](review.md#a-release) only puts these files together.

Any release may break things, and the README says so. List a change that breaks something like any other, in a line that says how it is now. Leave out how to come from an earlier version, and what still works from there.
