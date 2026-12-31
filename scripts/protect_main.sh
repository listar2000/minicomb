#!/usr/bin/env bash
# Set the merge rules of the GitHub repository. Run it after the first push to main, and again after changing it.
# It needs administrator rights. `gh` fills in {owner} and {repo} from the repository of the current folder.
set -euo pipefail

# Create the ruleset, or update it if it exists.
method=POST
path='repos/{owner}/{repo}/rulesets'
id=$(gh api "$path" --jq '.[] | select(.name == "main") | .id')
if [ -n "$id" ]; then
  method=PUT
  path="$path/$id"
fi

# No `bypass_actors`: the rules hold for everyone.
# GitHub merges a pull request by itself when these pass, so each job of ci.yml is here. Integration 15368 is GitHub
# Actions, so nobody can set a status by hand.
# The branch need not be up to date with main: with many pull requests open, each merge would send all the others back
# for an update and a new review.
gh api --silent --method "$method" "$path" --input - <<'JSON'
{
  "name": "main",
  "target": "branch",
  "enforcement": "active",
  "conditions": { "ref_name": { "include": ["~DEFAULT_BRANCH"], "exclude": [] } },
  "rules": [
    { "type": "deletion" },
    { "type": "non_fast_forward" },
    {
      "type": "pull_request",
      "parameters": {
        "allowed_merge_methods": ["squash"],
        "required_approving_review_count": 0,
        "dismiss_stale_reviews_on_push": false,
        "require_code_owner_review": false,
        "require_last_push_approval": false,
        "required_review_thread_resolution": false
      }
    },
    {
      "type": "required_status_checks",
      "parameters": {
        "strict_required_status_checks_policy": false,
        "required_status_checks": [
          { "context": "checks", "integration_id": 15368 },
          { "context": "new-tests", "integration_id": 15368 },
          { "context": "review", "integration_id": 15368 },
          { "context": "tests (1/8)", "integration_id": 15368 },
          { "context": "tests (2/8)", "integration_id": 15368 },
          { "context": "tests (3/8)", "integration_id": 15368 },
          { "context": "tests (4/8)", "integration_id": 15368 },
          { "context": "tests (5/8)", "integration_id": 15368 },
          { "context": "tests (6/8)", "integration_id": 15368 },
          { "context": "tests (7/8)", "integration_id": 15368 },
          { "context": "tests (8/8)", "integration_id": 15368 }
        ]
      }
    }
  ]
}
JSON

# A pull request's title and text become its commit, so main only gets titles that `checks` has checked.
# This comes after the rules, because auto-merge waits only for what they name.
gh api --silent --method PATCH 'repos/{owner}/{repo}' --input - <<'JSON'
{
  "allow_squash_merge": true,
  "allow_merge_commit": false,
  "allow_rebase_merge": false,
  "squash_merge_commit_title": "PR_TITLE",
  "squash_merge_commit_message": "PR_BODY",
  "delete_branch_on_merge": true,
  "allow_auto_merge": true
}
JSON

echo "main is protected."
