# Review and merging

How a change gets to `main`, without a person having to watch. It covers the author, the independent reviewer, and the merge.

```text
branch → pull request → CI and reviewer → fixes → both pass → author merges
```

## The author

1. Branch from the latest `main`. Name the branch `<area>/<what-it-does>`.
2. Make one change. If you find something else to fix, note it, or make another pull request.
3. Before you ask for a review, run the formatter, the linter, the type checker and [all tests](testing.md). Read your own diff once as if someone else wrote it.
4. Search the diff and the messages for keys. Include only what was written for this repository or is already public.
5. Open the pull request with the template. Fill in every section, and keep it short.
6. Ask for a review from an agent that has not worked on the change. Give it the pull request's number and the [reviewer's instructions](../../.agents/skills/review-branch/SKILL.md), and nothing else. Do not explain or defend the change: if the diff and its description don't make sense alone, that is a finding.

All review happens on the pull request, where everyone can read it, in as many rounds as the change needs. There is none before it and none after it. So open the pull request early, as a draft, and have each round posted there. Mark it ready (`gh pr ready N`) before you merge it. The reviewer can be an agent of your own team, wherever it runs. Prefer a model from another company than the author's, because it notices other things.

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

In docs and release notes, a finding is blocking only if someone who follows the sentence would lose work, money or a secret, or if the notes leave out something that breaks. Anything else that is wrong or imprecise there is minor.

A reviewer who finds nothing says so. Do not make up findings to look thorough, and do not block on taste.

The reviewer posts each round with GitHub's reviews. The first line names the commit and says whether anything is blocking, and CI makes the status `review` from it. The status belongs to that commit, so a new push needs another look, at what changed since. So does another base, because it changes what the pull request brings.

All agents use the maintainer's account, so GitHub cannot tell the reviewer from the author. Never write the review of your own change: nothing would stop it. A pull request can also change the job itself, or add another one with its name. So a change to CI needs the maintainer's approval.

## CI

| Status | It fails when |
| --- | --- |
| `checks` | Formatting, linting, types, unit tests or the package build fail, the title has the wrong form, a change of `src` has no [release note](writing.md#release-notes), or a release has more than it should. |
| `core` | A core test fails. |
| `layers` | A core test or a rule of an item's history fails on a real machine. |
| `core-suite` | An existing core test or fake was changed without the maintainer's approval, or the description leaves out what [testing](testing.md#when-to-write-a-test) asks for. |
| `review` | The newest review found something blocking, or is about an earlier commit. It is missing until there is a review. |

When a check fails, find out why. Do not rerun it hoping for a pass. A test that sometimes fails is a bug.

## Merging

The author merges, with a squash, as soon as all statuses pass on the latest commit and the branch has no conflicts with `main`. Before that, check that the newest review with a text, from the maintainer's account, names the base that the pull request has now. Never use administrator rights to get past a status.

When merging, leave links and comments that only concern the author's tools out of the commit message, but keep an approval line, so that `main` shows who approved:

```sh
gh api -X PUT "repos/{owner}/{repo}/pulls/N/merge" -f merge_method=squash -f sha=SHA -F commit_message=@FILE
```

These need the maintainer's approval first:

- a change to an existing core test or fake;
- a change to `protocols.py`, or to a public name in `minicomb`, that other parts of minicomb build on;
- a new dependency;
- a change to this guide, `AGENTS.md`, CI, or the protection of `main`;
- anything that spends money.

Correcting a mistake in the docs, also in this guide or `AGENTS.md`, needs no approval when it changes no rule.

If `main` is broken, fixing or reverting comes before all other work.

## A release

A release has nothing new in it. Run `scripts/release.sh 0.3.0` on a branch from the latest `main`, commit what it staged, and open the pull request.

CI makes the same release from `main` and compares. The reviewer does so too, because a pull request can change what CI does, and looks at whether the number fits. That is the whole review. A mistake in the notes is corrected in a pull request of its own, in `docs/releases/next/`, and never in the release.

Merge it by hand, never with auto-merge. Run `git fetch origin main` just before, and see that the release still begins at the latest `main`. If not, make it again, or a change that came in between has no note in it.

Merging it publishes the version. If a test fails then, nothing is published. Repair it, keep the version, and the next merge tries again.

## A change in many parts

Make small pull requests to `main`, each with its own review, for as long as `main` works after every one of them. Only when it would not, make them to a branch of their own. They get the same review and the same CI there. Bring `main` into that branch often, with `git merge origin/main` and a push, because a squash would lose the merge.

The last pull request brings the branch to `main`. What was reviewed on the way is not reviewed again: its reviewer only looks for what came without a review, such as the way a conflict with `main` was solved.
