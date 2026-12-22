# Architecture

Where each part of minicomb lives, and what may depend on what. Read it before you add a module or an import.

## How a run works

1. `cli.py` reads the command and the settings, imports the pipeline, and calls `run_pipeline`.
2. `runner.py` copies each item into a workspace and calls the pipeline, several items at once. It catches what the pipeline raises and gives the item its status.
3. A step makes a private copy of the workspace, runs your function on it, and swaps it in.
4. A loop gets a sandbox from the sandbox provider, uploads the workspace, and has the harness take a turn. It downloads the files, runs the checks, and sends the problems back.
5. When a call finishes, it is saved to the record. On a rerun, the saved call is used instead.
6. Everything that happens is an event. The record stores events. The run state is folded from them, and the display draws the run state.

## The modules

| Module | Its one job |
| --- | --- |
| `errors.py` | The exceptions that decide how an item ends. |
| `protocols.py` | What a plug-in implements. |
| `settings.py` | Reads the settings and makes plug-ins. |
| `events.py` | Events, and folding them into the run state. |
| `workspace.py` | Files in a folder. |
| `record.py` | Writes and reads the record. |
| `_context.py` | What a running step knows, for the other modules: its settings, saving calls, events and retries. |
| `_call.py` | One call: where it stands, reusing or saving it, and stopping what is left of it when it ends. |
| `_plugins.py` | Makes each plug-in of a run once. |
| `_secrets.py` | Finds keys in texts and files, and replaces them. |
| `_codec.py` | Values as JSON, for comparing and saving them. |
| `step.py` | Private copy, and swapping it in. |
| `checks.py` | Runs checks and reports. |
| `agent.py` | The loop, and chats. |
| `rubric.py` | Judging with a model. |
| `sandbox.py` | Sandboxes for a pipeline's own code. |
| `runner.py` | Runs a pipeline over items. |
| `harbor.py` | Checks and trials for Harbor tasks. |
| `cli.py` | The command line and its commands. |
| `_output.py` | What the commands print, apart from the display. |
| `_display.py` | Draws the run state. |
| `endpoint.py`, `harnesses/`, `sandboxes/`, `trials/` | The built-in plug-ins. |

## Boundaries

These keep the parts replaceable. The reviewer checks them.

- **A plug-in imports only `protocols`, `errors`, and settings types.** So a plug-in from outside is as good as a built-in one, and no plug-in depends on another.
- **Nothing outside `settings.py` names a built-in plug-in.** If code asks which sandbox provider it has, the protocol is missing something.
- **`_display.py` draws only the run state.** It never looks into the engine, so `watch` shows what `run` shows.
- **`workspace.py` knows nothing of runs, agents or sandboxes.** It works on any folder, without a run.
- **Only `record.py` reads or writes inside a record.** Its layout has one owner.
- **Harbor stays in `harbor.py` and `trials/harbor.py`.** A pipeline that makes something else pays nothing for it.
- **Only `runner.py` decides an item's status,** from the exception that reached it.
- **Retrying happens in one place,** `_context.py`. A plug-in raises `TransientError` and does not repeat a turn or a call itself, so that every such retry is seen and counted. The one exception is a harness that runs someone else's program: it may let that program repeat a single request, a bounded number of times, because the whole turn would be lost otherwise.

## Where new code goes

Ask in this order, and stop at the first yes.

1. Can the pipeline do it in a few lines of Python? Then it belongs in the pipeline. If it seems useful to others, add it to the guide as an example.
2. Is it about one service? Then it belongs in that plug-in, under `options`.
3. Do several pipelines need it, and does it make each of them simpler? Then add it to the module whose job it is.

A new module needs a job that no module in the table has. Add its row here in the same change.
