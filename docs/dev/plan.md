# Plan

How the implementation is split into pieces that agents build at the same time. For anyone who takes a piece, or hands them out.

Each piece owns some files and turns some core tests green. It is one pull request, or a few small ones. Anyone who builds a piece may assume that the others behave as their docstrings say.

## The pieces

| Piece | Files | Done when these pass | Needs |
| --- | --- | --- | --- |
| **workspace** | `workspace.py` | `test_workspace` | |
| **settings** | `settings.py` | `test_settings` | |
| **display** | `engine/events.py`, `cli/display.py` | `test_events`, `test_display` | |
| **models** | `plugins/endpoint.py`, `plugins/harnesses/basic.py` | `test_endpoint`, `test_basic_harness`; live `test_endpoint`, `test_harness` | settings and modal, but only for live `test_harness` |
| **modal** | `plugins/sandboxes/modal.py` | live `test_sandbox` | settings |
| **docker** | `plugins/sandboxes/docker.py` | live `test_sandbox` | settings |
| **claude-code** | `plugins/harnesses/claude_code.py` | live `test_harness` | settings, models, modal |
| **trials** | `plugins/trials/harbor.py` | live `test_trials` | settings |
| **values** | `engine/codec.py` | its own unit tests | workspace |
| **engine** | `engine/context.py`, `engine/step.py`, `engine/record.py`, `engine/runner.py` | `test_steps`, `test_run`, `test_resume` | workspace, settings, display, values |
| **checks** | `pipeline/checks.py`, `pipeline/sandbox.py` | `test_checks` | engine |
| **agent** | `pipeline/agent.py` | `test_loops`, `test_chats` | engine, checks |
| **harbor** | `harbor.py` | `test_harbor` | engine, checks |
| **rubric** | `pipeline/rubric.py` | `test_rubrics` | engine, checks, agent |
| **commands** | `cli/commands.py`, `cli/output.py` | `test_cli` | engine, display |

`test_pipelines` passes when all of them are in. Then the live `test_pipeline` runs a whole pipeline with real services.

## What has to wait

Nothing has to wait before it starts. **Needs** says what a piece has to have before its tests can pass, and so before it merges.

- **workspace**, **settings**, **display** and **models** are independent. Start and merge them in any order.
- The next four are plug-ins with only live tests. These load the plug-in through `load_plugin`, so they need **settings**. `test_harness` works in a Modal sandbox and makes the built-in endpoint. `test_trials` needs no sandbox of ours, because Harbor makes its own.
- **values** is small, and merges before anything else that uses `@check`. `pipeline/checks.py` and `harbor.py` make checks when they are imported, and that calls `source_of`, so without it `import minicomb` fails.
- **engine** is the largest piece and everything after it waits for it, so start it first and give it the most care. Its needs are small.
- The last five are written against the signatures in `engine/context.py` while the engine is being built. If one of these signatures does not fit, ask the engine's builder to change it, in a small pull request of its own.

```text
workspace ── values ─┐
display ─────────────┼─ engine ─┬─ checks ─┬─ agent ── rubric ─┐
settings ─┬──────────┘          │          └─ harbor ──────────┤
          │                     └─ commands ───────────────────┤
          ├─ docker, trials ───────────────────────────────────┼─ pipelines
          └─ modal ─┬─ claude-code ────────────────────────────┤
models ─────────────┴──────────────────────────────────────────┘
```

Some core tests also use a piece that merges later. A piece merges without them, and its pull request lists those that still wait. They turn green when the last piece they wait for merges.

| Piece | Tests that wait | For |
| --- | --- | --- |
| settings | 1 of 9, which makes the built-in endpoint | models |
| engine | 18 of 32: all of `test_resume`, 6 in `test_run` and 2 in `test_steps` | checks, agent or both, and 1 for checks and harbor |
| checks | 1 of 13, which runs a loop | agent |
| agent | 1 of 18, which uses the `basic` harness | models |
| commands | 3 of 11 | checks, agent or both |

**commands** imports the display from `cli/display.py`, so **display** merges first.

## Easy to get wrong

The core suite does not catch these. The builder decides how to test them, and the reviewer looks for them.

| Piece | Watch for |
| --- | --- |
| models | An answer that stalls while the connection stays open. The built-in endpoint gives up when nothing has arrived for five minutes. |
| engine | Retries that multiply. A turn that is retried makes completions that are retried too, so a service that stays down could be called many times. |
| engine | A `FileProblem` that a pipeline caught is still a `FileProblem` when it is raised again from the record. |
| checks | In `pipeline/sandbox.py`, uploads and downloads are retried, not only creating a sandbox. |
| values | The executable bit counts when files are compared. |
| engine, checks | A judge's chat is saved with the `verify` around it. |
| harbor | A saved `Path` keeps only the path. Rebuild `Trial.folder` from the saved `logs`, or it points to a deleted folder after a resume. |
| harbor | `solution_fails` with a folder replaces `solution/`. It does not merge into it. |

## Rules for a piece

- Its files are yours until it merges. Do not edit another piece's files.
- Do not change `protocols.py` or a public name. If the specification is wrong, propose the change in its own pull request, because others build on it.
- Open the first pull request early. A small part that works and merges helps the others more than a finished piece that waits.
- A live test spends money. The person who hands out the pieces says who runs them, and when.
