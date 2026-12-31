# Record

What a run saves, and the exact rules of resuming. [Under the hood](../write/under-the-hood.md#what-survives-a-crash) says what resuming means for how you write a pipeline.

| You want | Where it is |
| --- | --- |
| What an item made | `output/`, or [`minicomb export`](cli.md#minicomb-export-name---to-folder) |
| Why one was turned down | [`minicomb show ITEM`](cli.md#the-page-of-an-item), and the files in `last-attempt/` and `workspace/` |
| The files as they were earlier | [A version](#every-version-of-the-files) |
| To go on after a stop | [Resuming](#resuming) |

```text
records/runs/brave-silver-otter/      a run
├── input.json            the input file, with the paths of the copies below
└── happy-winter-horse/   an item, with all that belongs to it
    ├── item.json         its input, pipeline, settings and command, and how it ended: status, reason, problems, value, time, cost
    ├── events.jsonl      every event, one on each line
    ├── input/            a copy of the file or folder that it starts from, if it has one
    ├── output/           for an item that is done, what the pipeline made
    ├── workspace/        for a rejected or failed item, the files that its pipeline had
    ├── last-attempt/     for a rejected item, the files that were turned down
    ├── calls/            the messages and the sessions of each saved call that had some
    ├── services/<name>/  what each call of a service wrote, such as Harbor, if there were any
    └── history/          which files the item had at each point, and those that are on this computer
```

You can build on `output/`, `workspace/`, `last-attempt/`, `item.json` and `events.jsonl`. For a script, [`minicomb show --json`](cli.md#as-json) has what the pages say. When no command works in it, you can copy or move all of `records/`, or the folder of a run into the `records/runs/` of another place, and resuming still finds the saved calls. It needs the `item.json`, `events.jsonl`, `input/`, `history/` and `services/` of each item. The [name](cli.md#names) of a run or an item is that of its folder.

- **`item.json`** is there before the item starts, with its `name`, that of its `run`, and what was asked for. Its `input` has the prompt, and the path of the file or folder as you gave it. `output` is the name of its folder when you export it: the one from the input file, or else its own name. It gets a `status` when the item has ended, and only then the rest. `ran` says when it began and ended each time that it ran, also after a lost machine, in seconds since the Unix epoch, and `seconds` and `cost` count all of them. If `some_cost_unknown` is true, the cost in dollars may be higher, and with `some_cost_estimated` a part of it is [an estimate](../setup/providers/README.md#what-it-costs).
- **`input.json`** is an [input file](cli.md#the-input-file) for the same inputs. So `minicomb run PIPELINE -i records/runs/brave-silver-otter/input.json` starts a new run from them, also when your files are gone. Its `started_at` says when this run got its name.
- **`output/`** has what the pipeline's own step [`writes`](../write/pipelines.md#steps), so it is all you need to pass on. [Links in it](#links-in-the-output) may become files.
- **`workspace/`** has the files as the pipeline's own step had them, without what was only in a fork or in a step that did not finish.
- **`sessions/`** in the folder of a saved call has a file for each session of an agent, also a judge's, if the [harness](../setup/harnesses/README.md) keeps them: what the model thought, each command, and what it printed. It is saved after each reply, so it is there when an item fails later.
- **`services/<name>/`** has a folder for each call of that [service](../write/services.md), such as `call-1/`. If you delete one whose files the call returned, resuming makes the call again. In `harbor/`, each has the `logs` of a `solve`, and in `jobs/` what [Harbor's web page](../write/harbor.md#looking-into-trials) shows.

**Look for secrets before you pass a record on.** Minicomb takes out each key that `key_env` or `pass_env` names, except [in a form that it does not find](settings.md#keys-for-an-agent). It does not know other secrets. If an agent has a key from `pass_env`, treat all sessions as if they held it. While a service such as Harbor runs, its folder [may hold a key](../write/harbor.md#when-a-run-is-interrupted), also after a crash. Resuming replaces only the keys that it knows, and only in a folder where the service goes on.

**A record is as trusted as code,** because resuming imports the modules that it names, and `export --version` the sandbox provider. Do not use one from someone whose code you would not run. A version of minicomb reads only records in its own format. For any other, it stops and names the version that wrote it.

## Links in the output

The files in `output/` are ordinary files. A link that an agent made stays one if what it leads to is there too. A link to another file of the step becomes that file. One out of the workspace is left out.

If a pattern with `*` and a slash at its end delivers several folders, such as `writes="tasks/*/"`, each of them stands alone, also one inside another:

- A link that works within its folder stays as it is, because installed programs need them.
- A link to a file or folder outside becomes a copy, and two links to the same folder make two copies. A link in a copy that leads back into the copied folder leads into the copy.
- A link to the whole workspace is left out.
- What a pattern with `!` leaves out is missing in a copied folder too. But a link right to such a file or folder does bring it, so with `!input/` a folder still gets the one file of `input/` that it links to.

Without such a pattern, as with `writes=["one/", "two/"]`, a link from one folder to the other stays a link. An item fails if links add more than 200,000 files to one folder that stands alone, or more than 64 copies of folders in each other, because they could fill your disk.

## Several commands at the same time

Several `minicomb resume` can work in one record, also in different terminals and beside the `minicomb run` that started it. A command leaves an item alone while another one works on it. An item that still waits goes to only one of them, so no item runs twice. Each command tells how its own items ended, also if another one runs them again later. `--at-once` and the stop after three failures alike count for each command by itself, so two commands can use twice as many sandboxes.

## Every version of the files

Each reply, command or step that changes files makes a new [version](../glossary.md#version) of the item's files. [`minicomb show ITEM`](cli.md#the-page-of-an-item) lists them, also those that a check turned down, and [`minicomb export --version`](cli.md#minicomb-export-name---to-folder) copies all files of one. In Python:

```python
from pathlib import Path

from minicomb.engine.run.export import export
from minicomb.engine.record.record import Record

record = Record(Path("records/runs/brave-silver-otter"))
for version in record.versions("happy-winter-horse"):
    print(version.id, version.by, version.agent, version.files["changed"]["first"])

await export(record, Path("before"), "happy-winter-horse", "b6d0852")  # They are in before/happy-winter-horse/ then.
```

The record always has the names, sizes and hashes of the files of each version. Their contents are on the item's [machine](../glossary.md#machine). The [sandbox provider](../setup/sandboxes/README.md) saves them in the background, usually seconds after a change, and keeps the last save for 30 days, also when the item has ended. What no save has is lost with the machine. With Docker, the save is [a volume on your computer](../setup/sandboxes/docker.md#where-the-files-are).

## Resuming

`minicomb resume` goes on with the run that was started last, and `minicomb resume NAME` with another run or with one item. An item that is done or rejected stays as it is, also when you have changed the pipeline or the settings. The others start again, from the copy of their input in the record, and reuse their saved calls. Each keeps what `--set` changed for it. [The command line](cli.md#minicomb-resume-name) says where the pipeline and the settings are read from.

These calls are saved when they finish: `agent.work`, `verify`, `solve`, a [service](../write/services.md), a `ws.run` that ended with exit code 0, and any step that calls none of the first four and no other step. An outer step runs again and picks up the saved calls inside it. A `solve` with fewer valid trials than you asked for is not saved. A rejection is saved, and raised again when the item goes on.

A saved call is reused if the files that it made are still there, and if everything it depends on is the same:

- the files that it can see, which `sees` can narrow, what is in its `reading` folders, and its other arguments;
- the source of the step, or of the checks in a loop or a `verify`;
- the names, folders and arguments of the steps around it, but not their source, so you can edit an outer step and keep what is saved in it;
- the harness, model and options of each agent it uses, the model and options of each LLM and decider, and the options of each service with the source of its class and of those that it inherits from.

No other setting counts, so you can raise `reply_timeout_s`, use the same model from another provider, or change a sandbox, and keep the work. Only a service also depends on the `reply_timeout_s` of the agent that it runs.

A `Path` in a result or a rejection counts among the files that the call made, if it led to something in the item's folder when the call ended. For a link, only the link has to be there still.

**Give equal calls something that tells them apart.** The same call made twice in one item counts as two calls, so three drafts from one prompt stay three drafts. Which is which goes by the order in which they start in their step. Steps with the same name, folder and arguments are told apart by their order too, even when they see different files. So if a later run has more of them, fewer, or another order, if the files of one changed, or if one failed before it began, a call can get the result of another, or work is made and paid for again. An argument of its own for each step avoids this, such as `"prices"` in `chapter(ws, "prices")`.

A loop that was cut off continues from the last reply that the agent finished. Those files are checked first, which can cost another answer of a judge. If the checks refuse them, the agent goes on and has the attempts that were left.

An agent whose session was open [goes on in it](#sessions-that-go-on).

A service that was cut off starts anew, or [goes on with what it had written](../write/services.md#when-it-is-interrupted) if it can.

Two options make more again:

- **`--rejected`** gives rejected items a new chance. A rejected loop continues from its last attempt's files, checked first, with all its attempts. A rejected step runs again, and so does a `verify` that found problems. The rest is reused.
- **`--redo STEP`** makes the calls in that step again, in each item that called it, even one that is done. What came before that step is kept, so name the innermost step that you want again.

### Pausing

A pause is a crash that you make yourself, without its losses. `minicomb pause`, Ctrl-C and `kill` all do the same with an item that is running: its agents stop where they are, its machine is saved for the last time and stopped, and services are told to stop. Resuming goes on from there by the rules on this page, also in the middle of a reply. Only the message that the agent was just writing is lost.

- **The next item starts** in the place of one that you paused, up to `at_once`. If you pause a run, none does.
- **An item that had not begun** does not begin after `minicomb pause`. After Ctrl-C, it is `waiting`. Resuming takes both.
- **The time limit stands still.** `item_timeout_s` counts the time in which the pipeline worked on the item, over all pauses. A last save and the time after a crash do not count. Only an item that ended, such as one that took too long, has all of it again.
- **What a killed command left** can be paused too. That stops its sandboxes, but no program that a [service](../write/services.md) had started, such as Harbor. The item goes on from the save before.
- **An item that is paused already** can be paused again, to stop any sandboxes that are left.

### When a machine is lost

If a machine is lost during the run, its item starts again from the last save at once. When a save fails, the page of the item says why, because a new machine would lack what came after the save before. The next version tries again. The item fails when three starts, one after the other, found nothing more to reuse than the one before.

A run that goes on starts each item from its last save, so it needs the same `use` in `[sandbox.default]`. If the save is gone, the item makes and pays for all its calls anew. When that is because 30 days are over, `resume` says before it starts how many these are.

A run that is killed cannot stop its sandboxes. `show` lists them. `minicomb pause NAME` with the name of this run stops those of all its items that have not ended, and starts nothing. `minicomb resume NAME` stops all of them, also those of items that it does not go on with. Otherwise, each ends by itself after its `lifetime_s`. A killed run also leaves folders called `minicomb-...` in the temporary folder of your system, which you can delete.

### Sessions that go on

A save has more than the finished versions. It holds each open session with an agent as it was at that moment: what the agent remembers, the files it had half done, and what it had installed. When the item starts again, from the same record or after a lost machine, the pipeline's code runs again from the top. An agent finds its session if everything about it is as before: the call around it, the agent's harness, model and options, its first message, and the files that it saw then. This holds for every agent, whoever asked it: a loop, `agent.session`, a rubric or a check.

In a session that was found, each message that is the same as before, on the same files, gets what the save has:

- **A finished reply** is not asked for again. Its text and its files are taken from the save.
- **A reply that was going on** continues with its half-done files.
- **Nothing**, when the message or the files are others now. Then the agent answers in the same session, on the files that the workspace has. It may remember more than your pipeline does.

An agent starts a new session, on the files that are there, after `--redo`, when a key of the run or one of the agent's variables changed, when the settings in `[sandbox.default]` changed, and when the save is gone or its files can't be read. An LLM has no sandbox, so its questions are asked again.

What can be lost or made twice:

- **What an agent did after the last save.** While it works, minicomb asks for one about every five minutes. The agent may do its last step twice. On Sail, the last lines that a program wrote before a save can be missing too.
- **What an agent remembers of its last reply,** if the record has a loop's reply that is newer than the session in the save. The loop then goes on after that reply.
- **A session that is over.** It is not kept, so if the item starts again before its step has ended, it is made again. Put a session in a step of its own when something long comes after it.

### What it cannot see

- An outer step's own code runs each time that the item goes on. Put anything slow, random or external in a step of its own, also a timestamp, because files that differ each time make every later call differ too.
- A change in a helper function that a step or check calls does not count. Use `--redo STEP`.
- Neither does a value that a step or check takes from the function around it. Pass it as an argument, or to a check with `bind`.
- A `Path` that you pass to a step counts by its name, and not by what is in the file. Copy the file into the workspace, or pass its text.
- Minicomb reads the source of a step or check when Python defines it. If it is defined inside a function, that happens during the run, so do not edit the file until the run has ended.
