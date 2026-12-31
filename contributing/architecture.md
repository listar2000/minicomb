# Architecture

Where each part of minicomb lives, and what may depend on what. Read it before you add a file or an import.

## Where a file goes

| What it is about | Where |
| --- | --- |
| Writing Python for a pipeline | `docs/write/` |
| A command, a setting or what a run saved | `docs/run/` |
| A provider, harness or sandbox, or writing one | `docs/setup/` |
| What one public call takes, returns, costs or raises | Its docstring, from which `docs/api/` is made |
| Working on minicomb | `contributing/` |
| A change that users will notice | `releases/next/` |
| One example, with its prompts and data | The folder of that example |
| A picture | Beside the page that shows it. Those of the README are in `.github/images/` |
| Code | The module whose first lines say that this is its job, in [one of the folders](#the-folders) |

`docs/` is only for those who use minicomb. A page has a line in the index of its folder or in [the one of all docs](../docs/README.md), and a page here has one in [AGENTS.md](../AGENTS.md).

## How a run works

1. `cli/commands.py` reads the command and the settings, imports the pipeline, and calls `run_pipeline`. That draws a [name](../docs/glossary.md#name) for the run and for each item, and copies their inputs.
2. `engine/runner.py` notes in each item that this command is going to run it, and then runs several at once. For each, `engine/item.py` makes a [history](history.md), whose first commit has the item's file or folder, and calls the pipeline. It catches what the pipeline raises and gives the item its status.
3. A step works on a line of its own, from the commit where it starts. Each change makes a commit on that line. At the end, what the step may write lands on the line of its caller.
4. A loop opens a view of a commit, which is a folder in a sandbox where the harness's program runs for a reply. After that, what the agent may write becomes the next commit. The checks look at that commit, and the loop sends the problems back.
5. When a call finishes, it is saved to the record with the commits before and after it. On a rerun, the saved call is used instead, if the history still has them. At the end, the files that the item delivers come to the record.
6. Everything that happens to an item is an event. The record stores the events of each item in its folder. Whoever writes there holds the lock on them, so several commands can work in one record. To stop an item that another command has, `engine/pause.py` leaves a request that names that command. It looks for one before the item starts and then every second, and no other command heeds it. The run state is folded from them, and the page of the run draws the run state.

## The folders

Ten files are shared by everything else: `archive.py`, `errors.py`, `folders.py`, `patterns.py`, `protocols.py`, `providers.py`, `settings.py`, `shell.py`, `waiting.py` and `workspace.py`. The rest of `src/minicomb` is sorted by what it is for.

| Where | What it holds | What it may import |
| --- | --- | --- |
| `cli/` | The command line. | `engine/` and the shared files. `api_page.py`, which looks up the public names, also two of those |
| `components/` | Functions to fill in prompts, put together tasks, check them and revise them. | `__init__.py` uses only the public names of `minicomb`. `components/harbor.py` may also import `Trials`, `solve` and the checks from `minicomb.harbor`. |
| `harbor.py` | What a pipeline uses for Harbor tasks. | The public names of `minicomb`, three types of the shared files, and its own runner in `plugins/trials/` |
| `pipeline/` | What any pipeline is written with. | `engine/` and the shared files |
| `engine/` | Running a pipeline, and saving and resuming its calls. | The shared files |
| `plugins/` | The built-in plug-ins. | `protocols`, `errors`, `archive`, `shell`, `waiting` and settings types |

Imports go only this way, and a unit test checks it, so that you can understand a folder without reading the ones that use it. Nothing else imports from `plugins/`, because `settings.py` makes a plug-in from its name.

A module in a folder is private, except for the names that `minicomb/__init__.py` passes on and those that a guide in `docs/` mentions. That is why no file name starts with an underscore.

## The modules

The first lines of each module say what its one job is. To see all of them:

```sh
head -n 3 $(git ls-files 'src/minicomb/*.py')
```

To follow an item through the code, read `engine/runner.py`, `engine/item.py`, `pipeline/agent.py`, `engine/call.py` and `engine/line.py`, in this order. [The history of an item](history.md) has the rules for its files.

## Boundaries

These keep the parts replaceable. The reviewer checks them.

- **A plug-in imports only `protocols`, `errors`, `archive`, `shell`, `waiting` and settings types.** So a plug-in from outside is as good as a built-in one, and no plug-in depends on another.
- **A plug-in of minicomb says itself what it cannot work with,** in its method `check`. `engine/preflight.py` has only the rules about several plug-ins, so it stays small.
- **Nothing in `src` depends on `examples/`.** An example is a pipeline like any user's, so it uses only the public names of `minicomb`.
- **Nothing outside `settings.py` and `providers.py` names a built-in plug-in.** If code asks which sandbox provider it has, the protocol is missing something.
- **`cli/display.py` and the three pages, such as `cli/run_page.py`, draw only what the events say.** They import nothing else from `engine/` than `events.py`, `parts.py`, `stages.py` and `shortfall.py`, so `show --follow` shows what `run` shows.
- **`workspace.py` knows nothing of runs, agents or sandboxes.** It says what it needs of a line in a small protocol, and `engine/line.py` has the line.
- **Only `layers.py` and `on_machine.py` know where the views are.** Everything else uses the [history](history.md) and its rules.
- **Only `engine/names.py` knows what a name means.** Every command gives it what was typed and gets the folder of a run, and the item if there is one. It reads only the names of folders, and in `input.json` when a run was started.
- **Only `engine/record.py` reads or writes inside a record.** Its layout has one owner. There are two exceptions: a folder that it makes for a service or another program, such as Harbor, and the folder of an item's history, which belongs to `engine/home.py`.
- **Harbor stays in `harbor.py`, `components/harbor.py` and `plugins/trials/harbor.py`.** Importing `minicomb.components` alone must not register the Harbor service. `harbor.py` is a [service](../docs/write/services.md) like any user's, so it uses only the public names of `minicomb` and three types of settings and cost.
- **Only `engine/item.py` decides an item's status,** from the exception that reached it.
- **Retrying happens in one place,** `engine/context.py`. A plug-in raises `TransientError` and does not repeat a reply or a call itself, so that every such retry is seen and counted. Two exceptions run someone else's program. A harness may let its program repeat a single request, a bounded number of times, because the reply would otherwise break off. And Harbor repeats a trial that the platform spoiled, if the settings tell it to, because it can repeat just that one.

## Where new code goes

What a pipeline can do in a few lines of Python stays in the pipeline. Of the rest, what is about one service goes into its plug-in, under `options`, and what makes several pipelines simpler goes into the module whose job it is.
