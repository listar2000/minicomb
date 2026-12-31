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

1. Branch from the latest `main`, or from the branch that your change [builds on](#go-on-while-you-wait). Name the branch `<area>/<what-it-does>`.
2. Make one change. If you find something else to fix, note it, or make another pull request.
3. Before you ask for a review, run the formatter, the linter, the type checker and [all tests](testing.md). Read your own diff once as if someone else wrote it.
4. Search the diff and the messages for keys and for the name of a private project or company.
5. Open the pull request with the template. Fill in every section, and keep it short.
6. Ask for a review from an agent that has not worked on the change. Give it the pull request's number and the [reviewer's instructions](../.agents/skills/review-branch/SKILL.md), and nothing else. Do not explain or defend the change: if the diff and its description don't make sense alone, that is a finding.

All review happens on the pull request, where everyone can read it, in as many rounds as the change needs. There is none before it and none after it. So open the pull request early, as a draft, and have each round posted there. Mark it ready (`gh pr ready N`) before you merge it. The reviewer can be an agent of your own team, wherever it runs. Prefer a model from another company than the author's, because it notices other things.

Answer each finding with a fix, or with a reason not to. Push fixes as new commits, then ask the same reviewer to look again. When only minor findings are left, don't push for them. The change goes in, and your next pull request repairs them. If the rounds go on without need, and what is left is not about security, whoever leads the work can tell the reviewer to let the change pass. That is never the author of the change, and the review gives the reason. Never bypass a status on GitHub itself.

## Go on while you wait

A review or a CI run is no reason to stop. Ask for it, and meanwhile do work that does not need this change, on a branch from `main`. When the review comes, repair what is blocking first.

Build on a pull request only after its first review, because that is the one that most often finds something to do over. You need not wait for the repairs or the merge. Never have more than two open pull requests on top of each other.

Open the upper pull request early too, with the branch below as its base. It is reviewed for its own change while the lower one is still open, and they go in from the bottom up. Until yours has `main` as its base, keep it a draft, without auto-merge, or it would merge into the lower branch. Take what changes below with a rebase, not a merge, because the command here drops merge commits and what you settled in them. When the lower one is merged, GitHub makes `main` the base of yours. Then take your own commits there, where `LOWER` is the last commit of the lower branch that yours has:

```sh
git fetch origin main
git rebase --onto origin/main LOWER
git push --force-with-lease
```

With another branch below in place of `main`, use its new last commit in the second line. Most often, your files are the same as before. Then the reviewer only compares them, looks at what changed below, and does not read your change again.

## The reviewer

The reviewer is an agent, and never the one that wrote the change. It reads the diff, tries the code, and looks for what would hurt later. It does not fix anything itself.

It looks for:

- a wrong result, also when something fails, is cancelled, or happens twice;
- a key, the name of a private project or company, a sandbox left running, a path that escapes a workspace;
- a broken [boundary](architecture.md#boundaries), code that could be deleted, and anything that nobody needs yet;
- tests that [testing](testing.md) advises against, and a changed test that lets through what it caught before, unless that is meant;
- docs that don't match the behaviour or don't use the glossary's words. Read each changed paragraph without the diff, also in docstrings, and ask what a reader would do differently without the new sentence.

A finding names the file and line, says what goes wrong and when, and suggests a fix if there is a clear one. It is one of two kinds:

- **Blocking**: a wrong result, a leak, a broken boundary, or complexity that the next person will have to undo. Never a matter of taste.
- **Minor**: worth fixing, but the change is better merged than not.

In docs and release notes, a finding is blocking only if:

- someone who follows the sentence would lose work, money or a secret;
- the release notes leave out something that breaks;
- the docs tell of a fix instead of how things are, which is [a patch note](writing.md#docs);
- the docs get longer without a new feature or another good reason.

Anything else that is wrong or imprecise there is minor.

The reviewer posts each round with GitHub's reviews. The first line names the commit and says whether anything is blocking, and CI makes the status `review` from it. The status belongs to that commit, so a new push needs another look, but only at what changed since. After a rebase, or with another base, that is often nothing.

All agents use the maintainer's account, so GitHub cannot tell the reviewer from the author. Never write the review of your own change: nothing would stop it. A pull request can also change the job itself, or add another one with its name. So look closely at a change to CI.

## CI

| Status | It fails when |
| --- | --- |
| `checks` | Formatting, linting, types, unit tests or the package build fail, the title has the wrong form, a change of `src` has no [release note](writing.md#release-notes), or a release has more than it should. |
| `tests (1/8)` to `(8/8)` | A core test or a unit test fails in the container of `scripts/test.sh`. Each has an eighth of them. |
| `new-tests` | The description leaves out what [testing](testing.md#when-to-write-a-test) asks for, or why the [docs grew](writing.md#docs). |
| `review` | The newest review found something blocking, or is about an earlier commit. It is missing until there is a review. |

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

Pull requests go in as they get ready, not one after the other. Wait for another one only if yours needs it. Bring `main` into your branch only to solve a conflict. The reviewer then looks at how you solved it. Two changes that pass alone can break `main` together, so look at CI on `main` after the merge. If `main` is broken, repair or revert that first.

## A release

A release has nothing new in it. Run `scripts/release.sh 0.3.0` on a branch from the latest `main`, commit what it staged, and open the pull request.

CI makes the same release from `main` and compares. The reviewer does so too, because a pull request can change what CI does, and looks at whether the number fits. That is the whole review. A mistake in the notes is corrected in a pull request of its own, in `releases/next/`, and never in the release.

Merge it by hand, never with auto-merge. Run `git fetch origin main` just before, and see that the release still begins at the latest `main`. If not, make it again, or a change that came in between has no note in it.

Merging it publishes the version. If a test fails then, nothing is published. Repair it, keep the version, and the next merge tries again.

## A change in many parts

Make small pull requests to `main`, each with its own review, for as long as `main` works after every one of them. Only when it would not, make them to a branch of their own. They get the same review and the same CI there. Bring `main` into that branch often, with `git merge origin/main` and a push, because a squash would lose the merge.

The last pull request brings the branch to `main`. What was reviewed on the way is not reviewed again: its reviewer only looks for what came without a review, such as the way a conflict with `main` was solved.
