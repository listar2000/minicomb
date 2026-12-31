# Notes of the next version

For anyone whose change will be noticed by those who use minicomb. Add a file with one or two sentences to this folder, in the same pull request. The next release puts all of them together, and deletes the files.

Name it `+<what-it-is-about>.<kind>.md`, such as `+lost-saves.fixed.md`, with only small letters, digits and hyphens before the kind:

| Kind | For |
| --- | --- |
| `breaks` | Something that worked before and now works differently, or is gone |
| `new` | Something that people can do now |
| `fixed` | Something that did not work |

A change that needs two kinds gets two files. Write as [writing](../../contributing/writing.md#release-notes) says. Begin a link to a page of the repository with a slash, as in `[steps](/docs/write/pipelines.md#steps)`, and the release makes it lead to the page as it was in that version.

To see the notes so far, run `uv run towncrier build --draft --version next`.
