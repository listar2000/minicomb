# Command line

For anyone running a pipeline. The command line is the only public way to start and follow a run.

## `minicomb run PIPELINE [ITEMS] --out RECORD`

Runs a pipeline for each folder in `ITEMS`, except hidden ones such as `.git`. It ignores plain files beside them. `PIPELINE` is `file.py:name` or `package.module:name`. Without `ITEMS`, it runs once with an empty workspace.

| Option | What it does |
| --- | --- |
| `--settings FILE` | Use this settings file. |
| `--set KEY=VALUE` | Override a [setting](settings.md). It can be repeated. |
| `--at-once N` | Run this many items at the same time. |
| `--only ID` | Run only this item. It can be repeated. |
| `--again rejected` | Also run items that ended `rejected`. `failed` items always run again. |
| `--redo STEP` | Do not reuse this step's saved calls, and run again each item that called it. An item that was done has no results until it is done again. It can be repeated. |
| `--dry` | Load the pipeline and the settings, see that there are items and that no key is missing, print them, and start nothing. It needs no `--out`, and does not look into the record, so it does not check `--redo`. What an item needs shows only when it runs: an agent that the settings lack, the extra `harbor`, a wrong key, or a file that is not there. |

Running the same command again resumes the run. It then shows all items of the record, also those that had ended before.

Ctrl-C stops the sandboxes and keeps the record, so it is safe. Pressing it again does not skip that, because a sandbox left behind costs money. `kill` and closing the terminal do the same as Ctrl-C. To let a run outlive its terminal, start it with `nohup`.

Two things do not stop at the first Ctrl-C. When the pipeline's own code blocks the event loop, press it again after a second to interrupt that code. When code in a thread is still running, such as a check that hangs, minicomb cannot stop it: `run` tells you two seconds after the run has ended, and another Ctrl-C ends it.

The exit code is 0 when every item is done, 1 when one is not, and 2 for a mistake in the command or settings. With `--only`, just the items it names count. A run that you stop gives 1.

If the pipeline's file has a bug, `run` shows the line that broke. A bug that only shows while an item runs fails that item, and its reason names the line.

## `minicomb watch RECORD`

Follows a run from another terminal until it ends, with the same [page](#the-page-of-a-run) as `run`. Its exit code is that of the run, or 2 if there is no such record. Ctrl-C stops the watching, not the run.

If the process of the run died before it could end the record, `watch` and `show` say so.

## `minicomb show RECORD [ITEM]`

Shows the [page](#the-page-of-a-run) of a run, also of one that still goes on. With an item, shows its steps, the problems that stopped it, the value it returned and where its files are. The exit code is 0, or 2 if there is no such record or item.

```text
✗ otter   rejected   writer left problems after attempt 3 of 3: photos/ is empty

  step            time   attempts   tokens    cost
✗ field_guide    12:40          4   210.0k   $0.88
✓   draft         3:02          1    48.0k   $0.19
✗   photos        9:38          3   162.0k   $0.69

files          runs/june/items/otter/workspace/
last attempt   runs/june/items/otter/calls/0002-writer.work/files/
```

A step's figures include the steps inside it, and what earlier runs of the same record spent on it. `files` are those after the last step that finished. For an item that is done, `results` holds only the ones that the pipeline [makes](record.md). When a loop was rejected, `last attempt` holds the files that its checks turned down.

## The page of a run

`run`, `watch` and `show` all show a run in the same way. While it goes on, the page keeps up with it:

```text
  item      status      time     cost
⠋ heron     running     4:10    $0.31   writer in draft, attempt 2/3   1 problem: clear 3/5
    I'll rewrite the opening so that it names the habitat
⠋ kestrel   running     2:37    $0.12   painter in photos, attempt 1/3
    → Bash: ls images/
↻ osprey    running     9:42    $0.88   writer in draft, attempt 1/3
    retry 1: endpoint overloaded

! wren      failed      0:22    $0.00   KeyError: 'habitat' (guide.py:31, in photos)
✗ otter     rejected   12:40    $0.88   honest 2/5: The page says that the otter sleeps in…

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━───────────────────────────────────────
field_guide   12 items   14:05   $3.41   1.0M tokens
✓ 5 done   ✗ 1 rejected   ! 1 failed   ▸ 3 running   · 2 waiting   ↻ 1 retrying
```

- **A running item** says who works on it, in which step and in which attempt, and what the last checks found. The line below says what is done just now: the end of what the agent is writing, the last tool it used, that the checks are running, how many trials of a `solve` have ended, or the error being retried.
- **An item that was rejected or failed** says why.
- **The totals** are at the bottom. They count all runs of the record. Items that are done or waiting are only counted here.

When the run ends or you stop it, the page also has a row for each item that is done, with what the pipeline returned, and for each that was cut off, with where it was. What was found in a rejected item gets more room:

```text
✓ coot      done        6:01    $0.22   words: 412, photos: 3

✗ otter     rejected   12:40    $0.88   draft left problems after attempt 3 of 3
    honest 2/5   The page says that the otter sleeps in the water, but no photo shows that.
                 Say it as a guess, or leave it out.
```

`honest 2/5` is a criterion of a [rubric](pipelines.md) and its points, and the judge's reason follows. A criterion that has the points it needs is left out, because it does not stop the item. Three or more items that ended with the same words share a row. Below the totals are the commands that you may want next. They work as they stand, from the folder you are in.

A cost such as `$0.30+` may be higher, because the cost of a part was not reported, and `$ ?` means that no cost was reported. The [harness](harnesses/README.md) decides whether tokens and cost grow with each request to the model, or come when a turn ends.

In a terminal, a text that does not fit ends in `…`, and `show` with the item has all of it. When not all items fit on the screen, a line says how many are not shown. Those that may need a look then come first: the ones being retried, and the [quiet](glossary.md#quiet) ones. When the run has ended, no item, ID, path or command is left out or cut.

An item is quiet when nothing has happened in it for two minutes. `◷ 2 quiet` counts them, and each says for how long. Its agent may wait for a command that never ends or think for a long time, or a check or a single trial may be slow, so look at what it did last. An item that waits for several trials of a `solve` is not called quiet, because trials take long.

Control characters in what an agent writes are left out, so it cannot change your terminal.

### When the output is not a terminal

`run` and `watch` print one plain line for each change of an item's status, step or attempt, for each retry, and each time that more trials of a `solve` have ended. Each begins with how long the run has taken. `watch` begins with what is running already.

```text
   4:12  heron    running   writer in draft, attempt 2/3  1 problem: clear 3/5
  12:50  otter    rejected  12:40  $0.88  7/12 ended  draft left problems after attempt 3 of 3  1 problem: honest 2/5
```

The page of the run follows at the end. Its lines are as long as they need to be, up to 300 characters for one text.
