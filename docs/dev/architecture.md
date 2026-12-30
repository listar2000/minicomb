# Architecture

Where each part of minicomb lives, and what may depend on what. Read it before you add a module or an import.

## How a run works

1. `cli/commands.py` reads the command and the settings, imports the pipeline, and calls `run_pipeline`.
2. `engine/runner.py` calls the pipeline for each item, several items at once. It catches what the pipeline raises and gives the item its status.
3. The files of an item are a chain of commits, its [history](history.md). A step works on a line of its own, which begins at the newest commit, and lands what it changed when it ends.
4. A loop opens a view of a commit in a sandbox, with the harness installed, and runs the harness's program for a turn. It makes a commit of what the turn wrote, runs the checks on it, and sends the problems back.
5. When a call finishes, it is saved to the record. On a rerun, the saved call is used instead.
6. Everything that happens is an event. The record stores events. The run state is folded from them, and the page of the run draws the run state.

## The folders

Eight files are shared by everything else: `archive.py`, `errors.py`, `folders.py`, `patterns.py`, `protocols.py`, `providers.py`, `settings.py` and `workspace.py`. The rest of `src/minicomb` is sorted by what it is for.

| Where | What it holds | What it may import |
| --- | --- | --- |
| `cli/` | The command line. | `engine/` and the shared files |
| `harbor.py` | What a pipeline uses for Harbor tasks. | `pipeline/`, `engine/` and the shared files |
| `pipeline/` | What any pipeline is written with. | `engine/` and the shared files |
| `engine/` | Running a pipeline, and saving and resuming its calls. | The shared files |
| `plugins/` | The built-in plug-ins. | `protocols`, `errors`, `archive` and settings types |

Imports go only this way, and a unit test checks it, so that you can understand a folder without reading the ones that use it. Nothing imports from `plugins/`, because `settings.py` makes a plug-in from its name.

A module in a folder is private, except for the names that `minicomb/__init__.py` passes on and those that a guide in `docs/` mentions. That is why no file name starts with an underscore.

## The modules

| Module | Its one job |
| --- | --- |
| `archive.py` | Folders as tar files, for sandbox providers. |
| `errors.py` | The exceptions that decide how an item ends. |
| `folders.py` | Plain folders on this computer: list, copy, hash, without following links. |
| `patterns.py` | What a pattern in `sees` and `writes` covers. |
| `protocols.py` | What a plug-in implements. |
| `providers.py` | What a provider needs, and which kinds minicomb knows. |
| `settings.py` | Reads the settings and makes plug-ins. |
| `workspace.py` | What a pipeline does with its files: a workspace, and a version of one. |
| `harbor.py` | Checks and trials for Harbor tasks. |
| `pipeline/checks.py` | Runs checks and reports. |
| `pipeline/agent.py` | The loop, and chats. |
| `pipeline/rubric.py` | Judging with a model. |
| `pipeline/harness.py` | Runs an agent's turns, in the same way for every harness. |
| `pipeline/sandbox.py` | Sandboxes for a pipeline's own code, and for agents. |
| `engine/events.py` | Events, and folding them into the run state. |
| `engine/history.py` | What the engine needs of the [history of an item](history.md). |
| `engine/copies.py` | A history with a sandbox of its own for each view. |
| `engine/plain.py` | Commits as plain folders on this computer. |
| `engine/trees.py` | The files of a commit as a table: following links, and landing one commit on another. |
| `engine/line.py` | Where a workspace stands in the history, who may write what, and what lands. |
| `engine/commits.py` | What this computer knows of an item's commits: those that are not made yet, their files, and contents that were read. |
| `engine/waiting.py` | Waiting for threads, and for work that a cancellation may not cut in two. |
| `engine/parts.py` | What an item did, one part after the other, from its events. |
| `engine/stages.py` | The stages of a pipeline, and how the items move through them, from what they did. |
| `engine/record.py` | Writes and reads the record. |
| `engine/shortfall.py` | A criterion that lacks points, as text and in its parts. |
| `engine/context.py` | What a running step knows, for the other modules: its settings, saving calls, events and retries. |
| `engine/call.py` | One call: where it stands, reusing or saving it, and stopping what is left of it when it ends. |
| `engine/plugins.py` | Makes each plug-in of a run once, and reads the keys that the settings name. |
| `engine/preflight.py` | Asks the plug-ins, before a run starts, whether the settings can work together. |
| `engine/prices.py` | What tokens cost by public prices, when nobody says it. |
| `engine/secrets.py` | Finds keys in texts and files, and replaces them. |
| `engine/codec.py` | Values as JSON, for comparing and saving them. |
| `engine/step.py` | What a step is: its arguments, what it may write, and what it gives back. |
| `engine/runner.py` | Runs a pipeline over items. |
| `engine/starts.py` | Whether more items may start, or a provider answers nobody any more. |
| `plugins/endpoint.py`, `plugins/harnesses/`, `plugins/sandboxes/`, `plugins/trials/` | The built-in plug-ins. |
| `cli/commands.py` | The command line and its commands. |
| `cli/doubts.py` | What is probably a mistake in a run that is about to start. |
| `cli/providers.py` | Shows the providers of the machine, and adds one. |
| `cli/output.py` | What the commands print. |
| `cli/display.py` | Follows a run while it goes on, in a terminal and elsewhere. |
| `cli/run_page.py` | Draws the run state. |
| `cli/graph_page.py` | Draws the stages as a graph. |
| `cli/item_page.py` | Draws what an item did, and one attempt of it. |
| `cli/data.py` | A run, an item and an attempt as JSON. |
| `cli/text.py` | How every page writes numbers, texts by others, columns and commands. |

## Boundaries

These keep the parts replaceable. The reviewer checks them.

- **A plug-in imports only `protocols`, `errors`, `archive`, and settings types.** So a plug-in from outside is as good as a built-in one, and no plug-in depends on another.
- **A plug-in of minicomb says itself what it cannot work with,** in its method `check`. `engine/preflight.py` has only the rules about several plug-ins, so it stays small.
- **Nothing in `src` depends on `examples/`.** An example is a pipeline like any user's, so it uses only the public names of `minicomb`.
- **Nothing outside `settings.py` and `providers.py` names a built-in plug-in.** If code asks which sandbox provider it has, the protocol is missing something.
- **`cli/display.py`, `cli/run_page.py`, `cli/graph_page.py` and `cli/item_page.py` draw only what the events say.** They import nothing else from `engine/` than `events.py`, `parts.py`, `stages.py` and `shortfall.py`, so `watch` shows what `run` shows.
- **`workspace.py` knows nothing of runs, agents or sandboxes.** It says what it needs of a line in a small protocol, and `engine/line.py` has the line.
- **Only `engine/record.py` reads or writes inside a record.** Its layout has one owner. There are two exceptions: a folder that it makes for another program, such as Harbor, and the folder of an item's history, which `engine/plain.py` reads and writes.
- **Harbor stays in `harbor.py` and `plugins/trials/harbor.py`.** A pipeline that makes something else pays nothing for it.
- **Only `engine/runner.py` decides an item's status,** from the exception that reached it.
- **Retrying happens in one place,** `engine/context.py`. A plug-in raises `TransientError` and does not repeat a turn or a call itself, so that every such retry is seen and counted. Two exceptions run someone else's program. A harness may let its program repeat a single request, a bounded number of times, because the agent would otherwise forget the whole turn. And Harbor repeats a trial that the platform spoiled, if the settings tell it to, because it can repeat just that one.

## Where new code goes

Ask in this order, and stop at the first yes.

1. Can the pipeline do it in a few lines of Python? Then it belongs in the pipeline. If it seems useful to others, add it to the guide as an example.
2. Is it about one service? Then it belongs in that plug-in, under `options`.
3. Do several pipelines need it, and does it make each of them simpler? Then add it to the module whose job it is.

A new module needs a job that no module in the table has. Add its row here in the same change.
