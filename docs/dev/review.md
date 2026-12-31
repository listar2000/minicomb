# Review and merging

How a change gets to `main`, without a person having to watch. It covers the proposal, the author, the independent reviewer, and the merge.

```text
approved proposal → branch → pull request → CI and reviewer → fixes → both pass → GitHub merges
```

## The proposal

What gets built starts as a short proposal, and the maintainer approves it. It says:

- what someone can do afterwards, and the plan up to the merged pull requests;
- which sensitive things the work may touch, such as keys or the protection of `main`;
- for runs that cost money, a rough budget and an upper bound.

This is the only approval. After it, the author and the reviewer decide everything else, and no pull request waits for the maintainer. Repairing a bug or the docs needs no proposal.

## The author

1. Branch from the latest `main`. Name the branch `<area>/<what-it-does>`.
2. Make one change. If you find something else to fix, note it, or make another pull request.
3. Before you ask for a review, run the formatter, the linter, the type checker and [all tests](testing.md). Read your own diff once as if someone else wrote it.
4. Search the diff and the messages for keys and for the name of a private project or company.
5. Open the pull request with the template. Fill in every section, and keep it short.
6. Ask for a review from an agent that has not worked on the change. Give it the pull request's number and the [reviewer's instructions](../../.agents/skills/review-branch/SKILL.md), and nothing else. Do not explain or defend the change: if the diff and its description don't make sense alone, that is a finding.

All review happens on the pull request, where everyone can read it, in as many rounds as the change needs. There is none before it and none after it. So open the pull request early, as a draft, and have each round posted there. Mark it ready (`gh pr ready N`) before you merge it. The reviewer can be an agent of your own team, wherever it runs. Prefer a model from another company than the author's, because it notices other things.

Answer each finding with a fix, or with a reason not to. Push fixes as new commits, then ask the same reviewer to look again. If the rounds go on without need, and what is left is not about security, whoever leads the work can tell the reviewer to let the change pass. That is never the author of the change, and the review gives the reason. Never bypass a status on GitHub itself.

## The reviewer

The reviewer is an agent, and never the one that wrote the change. It reads the diff, tries the code, and looks for what would hurt later. It does not fix anything itself.

It asks, in this order:

1. **Is it right?** Does it do what the specification says, also when something fails, is cancelled, or happens twice? Would a test catch it if it broke?
2. **Is it safe?** No keys, no name of a private project or company, no sandbox left running, no path that escapes a workspace.
3. **Does it belong?** Do the [boundaries](architecture.md#boundaries) hold? Could a pipeline do this itself? Does it build or optimise something that nobody needs yet?
4. **Is it as simple as it can be?** What could be deleted? Is there a second way to do something that already has one?
5. **Are the tests worth having?** Do they follow [testing](testing.md)? Pick one of the new tests that the description names, break what it is there for, and see that it fails and no other does. If an existing test changed, was its behaviour meant to change?
6. **Does it read well?** Glossary words, plain sentences, docs changed together with behaviour.

A finding names the file and line, says what goes wrong and when, and suggests a fix if there is a clear one. It is one of two kinds:

- **Blocking**: a wrong result, a leak, a broken boundary, or complexity that the next person will have to undo.
- **Minor**: worth fixing, but the change is better merged than not.

A reviewer who finds nothing says so. Do not make up findings to look thorough, and do not block on taste.

The reviewer posts each round with GitHub's reviews. The first line names the commit and says whether anything is blocking, and CI makes the status `review` from it. The status belongs to that commit, so a new push needs another look, at what changed since. So does another base, because it changes what the pull request brings.

All agents use the maintainer's account, so GitHub cannot tell the reviewer from the author. Never write the review of your own change: nothing would stop it. A pull request can also change the job itself, or add another one with its name. So look closely at a change to CI.

## CI

| Status | It fails when |
| --- | --- |
| `checks` | Formatting, linting, types, unit tests or the package build fail, or the title has the wrong form. |
| `core` | A core test fails. |
| `layers (0)`, `(1)`, `(2)` | A core test or a rule of an item's history fails on a real machine. Each has a third of the tests. |
| `new-tests` | The description leaves out what [testing](testing.md#when-to-write-a-test) asks for. |
| `review` | The newest review found something blocking, or is about an earlier commit. It is missing until there is a review. |

When a check fails, find out why. Do not rerun it hoping for a pass. A test that sometimes fails is a bug.

## Merging

The author merges last, when no review is under way. Read the base and the latest commit of the pull request again, and check that the newest review with a text, from the maintainer's account, passes that commit against that base. Then turn on auto-merge. GitHub squashes the pull request into `main` as soon as all statuses pass and there is no conflict.

```sh
gh pr merge N --auto --squash --body-file FILE
```

This is only for `main`: on any other branch it merges at once, without waiting. An agent in the cloud may also lack the command. In both cases, wait until every job in the table above has passed, check the review in the same way, and merge the commit yourself:

```sh
gh api -X PUT "repos/{owner}/{repo}/pulls/N/merge" -f merge_method=squash -f sha=SHA -F commit_message=@FILE
```

Auto-merge stays on when you push. So turn it off with `gh pr merge N --disable-auto` before you push, change the base or ask for another review, and begin this section again after it.

The file has the commit message. Leave links and comments that only concern the author's tools out of it.

Pull requests go in as they get ready, not one after the other. Wait for another one only if yours needs it. Bring `main` into your branch only to solve a conflict. The reviewer then looks at how you solved it. Two changes that pass alone can break `main` together, so look at CI on `main` after the merge.

If `main` is broken, fixing or reverting comes before all other work.

## A change in many parts

Make small pull requests to `main`, each with its own review, for as long as `main` works after every one of them. Only when it would not, make them to a branch of their own. They get the same review and the same CI there. Bring `main` into that branch often, with `git merge origin/main` and a push, because a squash would lose the merge.

The last pull request brings the branch to `main`. What was reviewed on the way is not reviewed again: its reviewer only looks for what came without a review, such as the way a conflict with `main` was solved.
