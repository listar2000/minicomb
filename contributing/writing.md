# Writing

For docs, comments, commit messages, pull requests and release notes, and for messages to the people we work with.

Write the way you would explain it to a colleague who has not seen the code. Use ordinary words and whole sentences. Then cut what they don't need.

- **Use the [glossary](../docs/glossary.md)'s word for a concept, and only that word.** If you find two words for one thing, fix it. If a concept has no entry, add one.
- **Start with what the reader needs.** Open a page with what it helps them do or decide, and a pull request with why the change is needed.
- **Describe what is, not how it came to be.** "Now", "no longer" and "instead of the old" mean nothing to a later reader. History belongs in the commit message.

## Docs

They stay short because a change replaces text more often than it adds some. The skill [`writing-docs`](../.agents/skills/writing-docs/SKILL.md) takes you through it.

- **A fix earns a sentence only if it changes what readers do, can rely on, pay for or may lose.** If it only makes true what the page already says, the page stays as it is. A sentence that tells of the fix is a patch note, also when it is in the present tense. "Minicomb asks the service again" is one, and "a cost can take half a minute to appear" is not.
- **When a rule changes, rewrite the rule.** Don't add an exception behind it, or somewhere else.
- **The docs get longer only for a new feature, or for a missing fact that readers need.** A line in the pull request that begins with `Docs grew:` then names it. CI counts the words, without the API reference, the release notes and the skills.
- **Give a measurement with its conditions,** such as the models and the number of items. The details of an example's runs are in its `NOTES.md`.
- **Repeat a warning only where a reader could lose work, money or a secret.** Everything else has one home, and other pages link to it:

| Fact | Its home |
| --- | --- |
| What happens while a pipeline runs, and what that means for how you write one | [Under the hood](../docs/write/under-the-hood.md), without names from the code |
| Which calls to use for what, and how they work together | [Pipelines](../docs/write/pipelines.md) |
| What one public call takes, returns, costs or raises | Its docstring, from which [the API reference](../docs/api/README.md) and `minicomb api` are made |
| A command, the input file, or how to read a page of the terminal | [Command line](../docs/run/cli.md) |
| What a setting means, and where keys come from | [Settings](../docs/run/settings.md) |
| What a run saves, and what resuming uses again | [Record](../docs/run/record.md) |
| What is true for all providers, harnesses or sandboxes, such as how a cost is found | The `README.md` of that folder in `docs/setup/` |
| What is special about one of them | Its own page, so that nobody else has to read it |
| What a word means | [Glossary](../docs/glossary.md) |

## Docstrings and comments

A docstring tells a caller what they can rely on. A comment gives a reason that the code cannot show. If a comment says what the next line does, delete it or rename something.

## Titles, commits and pull requests

`<area>: <summary>`

The area is a module or folder, such as `agent`, `cli`, `docs` or `modal`. The summary starts with a lowercase verb in the imperative, has no final period, and the whole title is under 70 characters. For example: `agent: stop a loop when the same problems repeat`.

The body says why, and how the change meets that need, for a reader who has the diff. Two short paragraphs are usually enough. If it needs more, it may be two changes. A pull request is squashed into one commit, whose title is the pull request's title.

## Release notes

Write them with the change: one or two sentences in a file of their own, in [`releases/next/`](../releases/next/README.md). Say what is different for someone who uses minicomb, and what you did not try, if they should know. [A release](review.md#a-release) only puts these files together.

Any release may break things, and the README says so. List a change that breaks something like any other, in a line that says how it is now. Leave out how to come from an earlier version, and what still works from there.
