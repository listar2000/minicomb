# Review and merging

How a change gets to `main`, without a person having to watch. It covers the author, the independent reviewer, and the merge.

```text
branch → pull request → CI and reviewer → fixes → both pass → author merges
```

## The author

1. Branch from the latest `main`. Name the branch `<area>/<what-it-does>`.
2. Make one change. If you find something else to fix, note it, or make another pull request.
3. Before you open the pull request, run the formatter, the linter, the type checker and [all tests](testing.md). Read your own diff once as if someone else wrote it.
4. Search the diff and the messages for keys. Include only what was written for this repository or is already public.
5. Open the pull request with the template. Fill in every section, and keep it short.
6. Ask for a review from an agent that has not worked on the change. Give it the pull request's number and the [reviewer's instructions](../../.agents/skills/review-branch/SKILL.md), and nothing else. Do not explain or defend the change: if the diff and its description don't make sense alone, that is a finding.

Answer each finding with a fix, or with a reason not to. Push fixes as new commits, then ask the same reviewer to look again. If you and the reviewer still disagree after two rounds, ask the maintainer.

## The reviewer

The reviewer is an agent, and never the one that wrote the change. It reads the diff, tries the code, and looks for what would hurt later. It does not fix anything itself.

It asks, in this order:

1. **Is it right?** Does it do what the specification says, also when something fails, is cancelled, or happens twice? Would a test catch it if it broke?
2. **Is it safe?** No keys, nothing from a source that is not public, no sandbox left running, no path that escapes a workspace.
3. **Does it belong?** Do the [boundaries](architecture.md#boundaries) hold? Could a pipeline do this itself? Is there an option, class or layer that has no use today?
4. **Is it as simple as it can be?** What could be deleted? Is there a second way to do something that already has one?
5. **Are the tests worth having?** Do they follow [testing](testing.md)? Pick one of the new tests that the description names, break what it is there for, and see that it fails and no other does. Has the core suite been bent?
6. **Does it read well?** Glossary words, plain sentences, docs changed together with behaviour.

A finding names the file and line, says what goes wrong and when, and suggests a fix if there is a clear one. It is one of two kinds:

- **Blocking**: a wrong result, a leak, a broken boundary, a bent core test, or complexity that the next person will have to undo.
- **Minor**: worth fixing, but the change is better merged than not.

A reviewer who finds nothing says so. Do not make up findings to look thorough, and do not block on taste.

The reviewer posts one comment with its findings, and then sets the commit status `review` on the head commit: `success` if nothing is blocking, otherwise `failure`. The status belongs to that commit, so a new push needs another look.

## CI

| Status | It fails when |
| --- | --- |
| `checks` | Formatting, linting, types, unit tests or the package build fail, or the title has the wrong form. |
| `core` | A core test fails. |
| `layers` | A core test or a rule of an item's history fails on a real machine. |
| `core-suite` | An existing core test or fake was changed without the maintainer's approval, or the description leaves out what [testing](testing.md#when-to-write-a-test) asks for. |
| `review` | The reviewer found something blocking. It is missing until the reviewer is done. |

When a check fails, find out why. Do not rerun it hoping for a pass. A test that sometimes fails is a bug.

## Merging

The author merges, with a squash, as soon as all statuses pass on the latest commit and the branch has no conflicts with `main`. Never use administrator rights to get past a status.

When merging, leave links and comments that only concern the author's tools out of the commit message (`gh pr merge --squash --body-file FILE`), but keep an approval line, because CI on `main` reads it.

These need the maintainer's approval first:

- a change to an existing core test or fake;
- a change to `protocols.py`, or to a public name in `minicomb`, that other parts of minicomb build on;
- a new dependency;
- a change to this guide, `AGENTS.md`, CI, or the protection of `main`;
- anything that spends money or publishes a release.

If `main` is broken, fixing or reverting comes before all other work.
