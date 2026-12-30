# Record

For anyone looking into a run, or building on what it saved.

```text
runs/june/
├── run.json              the pipeline, settings and items, the command, and which minicomb wrote it
├── events.jsonl          every event, one on each line
├── results/<id>/         what the pipeline made, for each item that is done
├── harbor/               what Harbor wrote about each trial, if there were any
└── items/<id>/
    ├── outcome.json      status, reason, problems, value, and a hash of its input
    ├── workspace/        for a rejected or failed item, the files that its pipeline had
    ├── last-attempt/     for a rejected item, the files that were turned down
    ├── calls/            saved calls: their problems, chat and sessions
    ├── history/          the item's files at each point, as far as they are on this computer
    └── machine.json      its sandboxes that run, and its last save
```

What you can use from outside is `results/<id>/`, `items/<id>/workspace/`, `items/<id>/last-attempt/`, `items/<id>/outcome.json` and `events.jsonl`. For a script, [`minicomb show --json`](cli.md#as-json) has what the pages say, and in Python, `minicomb.engine.record.open_record` reads all of it.

`results/<id>/` holds the files that match the `writes` of the pipeline's own step, or all of them if it has none. It is a copy, so `results/` is all you need to pass on. A link stays a link if it leads to something that is there too. One to another file of the step arrives as that file, and any other is left out. Only an item that is done has a folder there. (If the run crashes in the moment when an item ends, the folder may come without the `done`, until the item runs again.)

While an item runs, its files are in its sandboxes and in `history/`, whose form is private. [Fetch](#getting-the-files-of-a-version) them from there. Some come here when it ends: those of a rejected or failed item to `workspace/`, as the pipeline's own step had them, without what was only in a fork or in a step that did not finish. `last-attempt/` has what the loop or step that ended a rejected item had made. In `outcome.json`, a dataclass that the pipeline returned is an object, and a workspace is the names of its files.

If the [harness](harnesses/README.md) keeps sessions, the folder of a saved call also has `sessions/`, with a file for each chat with an agent in that call, also a judge's. There you see how the agent worked: what the model thought, each command and what it printed. Each line is one entry, in the harness's own form. A long chat can take a megabyte. A session is saved after each turn of a loop, so you also find it when an item fails later. Look in the folder then, because `open_record` leaves out a loop that was cut off. A chat that a step drives itself has none if the step also makes other calls, because such a step is not saved.

Harbor writes in `harbor/` while it works, and [its web page](harbor.md#looking-into-trials) shows what is there. It is the only copy: a saved `solve` has the rewards and points to the folders of its trials. If you delete them, a resumed run makes that `solve` again. Those of the trials that a check ran are never read again.

No key that `key_env` or `pass_env` names in the settings is written to the record, except in a form that minicomb [does not find](settings.md#keys-for-an-agent), such as a part of it. Minicomb does not know other secrets, such as a `MODAL_TOKEN_SECRET` that no `pass_env` names, so keep them out of files and messages, and out of a sandbox's image. A session has everything that a command printed, so look for such secrets before you pass a record on. While Harbor runs, its folders [may hold a key](harbor.md#looking-into-trials). If any agent has a key from `pass_env`, treat all sessions as if they held that key. A model that thinks about a key may spell it out with spaces, and a program may print a key of several lines with a number or a sign in front of each, as in a diff, and minicomb finds neither.

## Getting the files of a version

Whenever a turn, a command, a step or your own code changed files, that is a new [version](glossary.md#version) of the item's files. [`minicomb show RECORD ITEM`](cli.md#the-page-of-an-item) lists them all, with what made each and what it changed. That includes the attempts that a check turned down. [`minicomb fetch`](cli.md#minicomb-fetch-record-item-version---to-folder) puts the files of any of them into a folder:

```sh
minicomb fetch runs/june otter b6d0852 --to otter-b6d0852
```

In Python, `versions` has the list, and `fetch` does the same:

```python
from pathlib import Path

from minicomb.engine.fetch import fetch
from minicomb.engine.record import open_record

record = open_record(Path("runs/june"))
for version in record.versions("otter"):
    print(version.id, version.by, version.agent, version.files.changed.first)

await fetch(record, "otter", "b6d0852", Path("otter-b6d0852"))
```

[Where the files are](#where-the-files-are) decides what this takes: nothing, or a sandbox for a few seconds, and for how long it works.

## Resuming

Running a command again with the same `--out` resumes the run. Items that are done or rejected keep their status. The others start again and reuse their saved calls.

These calls are saved when they finish: `agent.work`, `verify`, `solve`, a `ws.run` that ended with exit code 0, and any step that calls none of the first three and no other step. An outer step runs again and picks up the saved calls inside it. A `solve` with fewer valid trials than you asked for is not saved.

A saved call is reused when everything it depends on is the same:

- the files that it can see, which `sees` can narrow, and its arguments;
- the source of the step, or of the checks in a loop or a `verify`;
- the harness, model and options of each agent it uses, and the model and options of each LLM.

And the files that it made have to be there still: see [below](#where-the-files-are).

So if you change a late step, a rerun keeps the earlier calls and continues from there. No other setting counts, so you can raise `turn_timeout_s`, or use the same model from another provider, or another sandbox, and keep the work. Only a `solve` also depends on the `turn_timeout_s` of its solver, because more time can change how many trials pass. The same call made twice in one item counts as two calls, so three drafts from one prompt stay three drafts.

A loop that was cut off, by an error, a crash or Ctrl-C, continues from the last turn that the agent finished. Those files are checked first. If the checks refuse them, a new chat starts with them and has the attempts that were left. If none was left, the loop ends as it would have without the break.

A rejection is saved too, and raised again on a rerun, so a pipeline that catches one takes the same path.

`--again rejected` starts rejected items again and gives them a new chance. A rejected loop continues from its last attempt's files, checked first, with all its attempts. A rejected step runs again, and so does a `verify` that found problems. The rest is reused.

`--redo STEP` makes the calls in that step again, and starts each item again that called it, even one that is done.

### Where the files are

This depends on the [sandbox provider](sandboxes/README.md) in `[sandbox.default]`.

- **At Docker,** they are in `history/` on this computer, and stay there with the record.
- **At Modal and Sail,** an item has one machine, and its files are there. After each turn and each step, the provider saves them in the background, and keeps the newest save for 30 days, also when the item has ended. A run that goes on starts from it.

If a machine is lost during the run, its item starts again from the last save at once, and reuses the calls whose files that save has. Its page says how often this happened. It fails when three starts, one after the other, found nothing more to reuse than the one before.

After 30 days, the save is gone. The item can still run again, but it makes and pays for all its calls anew, and `run` says before it starts how many these are. The results and the chats stay.

A run that goes on needs the same `use` in `[sandbox.default]`, because another provider does not have the files. The other settings there may change.

A run that is killed cannot stop its sandboxes. `machine.json` names them, `show` lists them, and the next run with the same `--out` stops them. If there is none, each ends by itself after its `lifetime_s`.

### What it cannot see

- An outer step's own code runs on every rerun. Put anything slow, random or external in a step of its own. That includes a timestamp, because files that differ each time make every later call differ too.
- Minicomb cannot see a change in a helper function that a step or check calls. Use `--redo STEP`.
- Minicomb cannot see a value that a step or check takes from the function around it. Pass it as an argument, or to a check with `bind`.
- A `Path` that you pass to a step counts by its name, and not by what is in the file. Copy the file into the workspace, or pass its text.
- Minicomb reads the source of a step or check when Python defines it. If it is defined inside a function, that happens during the run, so do not edit the file until the run has ended.
- A value from the record is a copy. An object that was in it twice is there as two.

`sys.exit` in a step or a check fails its item. In a task of your own that is neither, it ends the run, with that exit code, even while items still wait.

A run that is killed leaves its private copies in the system's temporary folder, in folders called `minicomb-...`. Delete them yourself.

A version of minicomb reads only records in its own format, whose number is in `run.json`. For any other, `run`, `watch` and `show` stop before they do anything, and name the version that wrote it.

A record is as trusted as code, because resuming imports the modules it names. Do not resume a record from someone whose code you would not run.
