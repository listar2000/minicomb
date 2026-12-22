# Plan

How the implementation is split into pieces that agents build at the same time. For anyone who takes a piece, or hands them out.

Each piece owns some files and turns some core tests green. It is one pull request, or a few small ones. Anyone who builds a piece may assume that the others behave as their docstrings say.

## The pieces

| Piece | Files | Done when these pass | Needs |
| --- | --- | --- | --- |
| **workspace** | `workspace.py` | `test_workspace` | |
| **settings** | `settings.py` | `test_settings` | |
| **display** | `events.py`, and the display in `cli.py` | `test_events`, `test_display` | |
| **models** | `endpoint.py`, `harnesses/basic.py` | `test_endpoint`, `test_basic_harness`; live `test_endpoint`, `test_harness` | |
| **modal** | `sandboxes/modal.py` | live `test_sandbox` | |
| **docker** | `sandboxes/docker.py` | live `test_sandbox` | |
| **claude-code** | `harnesses/claude_code.py` | live `test_harness` | a real sandbox |
| **trials** | `trials/harbor.py` | live `test_trials` | a real sandbox |
| **values** | `_codec.py` | its own unit tests | workspace |
| **engine** | `_context.py`, `step.py`, `record.py`, `runner.py` | `test_steps`, `test_run`, `test_resume` | workspace, settings, display, values |
| **checks** | `checks.py`, `sandbox.py` | `test_checks` | engine |
| **agent** | `agent.py` | `test_loops`, `test_chats` | engine, checks |
| **harbor** | `harbor.py` | `test_harbor` | engine, checks |
| **rubric** | `rubric.py` | `test_rubrics` | engine, checks, agent |
| **commands** | the commands in `cli.py` | `test_cli` | engine, display |

`test_pipelines` passes when all of them are in. Then the live `test_pipeline` runs a whole pipeline with real services.

## What has to wait

Nothing has to wait before it starts. **Needs** says what a piece has to have before its tests can pass, and so before it merges.

- The first eight pieces are independent. Start and merge them in any order. **claude-code** and **trials** can be written at once, but tried only when **modal** or **docker** works.
- **values** is small, and merges before anything else that uses `@check`. `checks.py` and `harbor.py` make checks when they are imported, and that calls `source_of`, so without it `import minicomb` fails.
- **engine** is the largest piece and everything after it waits for it, so start it first and give it the most care. Its needs are small.
- The last five are written against the signatures in `_context.py` while the engine is being built. If one of these signatures does not fit, ask the engine's builder to change it, in a small pull request of its own.
- A few tests of **engine** also use a loop or a check. They turn green when **checks** and **agent** merge. The same goes for a few tests of **checks** and **commands**. The pull request lists the tests that still wait, and what they wait for.

```text
workspace ── values ─┐
settings ────────────┼─ engine ─┬─ checks ─┬─ agent ── rubric ─┐
display ─────────────┘          │          └─ harbor ──────────┼─ pipelines
                                └─ commands ───────────────────┤
models, modal, docker, claude-code, trials ────────────────────┘
```

**display** and **commands** both write in `cli.py`. **display** merges first, and each stays in its own functions.

## Easy to get wrong

The core suite does not catch these. The builder decides how to test them, and the reviewer looks for them.

| Piece | Watch for |
| --- | --- |
| engine | Retries that multiply. A turn that is retried makes completions that are retried too, so a service that stays down could be called many times. |
| engine | A `FileProblem` that a pipeline caught is still a `FileProblem` when it is raised again from the record. |
| checks | In `sandbox.py`, uploads and downloads are retried, not only creating a sandbox. |
| values | The executable bit counts when files are compared. |
| engine, checks | A judge's chat is saved with the `verify` around it. |
| harbor | A saved `Path` keeps only the path. Rebuild `Trial.folder` from the saved `logs`, or it points to a deleted folder after a resume. |
| harbor | `solution_fails` with a folder replaces `solution/`. It does not merge into it. |

## Rules for a piece

- Its files are yours until it merges. Do not edit another piece's files.
- Do not change `protocols.py` or a public name. If the specification is wrong, propose the change in its own pull request, because others build on it.
- Open the first pull request early. A small part that works and merges helps the others more than a finished piece that waits.
- A live test spends money. The person who hands out the pieces says who runs them, and when.
