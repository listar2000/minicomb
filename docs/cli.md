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

Shows the same display as `run`, from another terminal, until the run ends. Its exit code is that of the run, or 2 if there is no such record. Ctrl-C stops the watching, not the run.

If the process of the run died before it could end the record, `watch` and `show` say so.

## `minicomb show RECORD [ITEM]`

Shows how a run went, and what the pipeline returned for each item that is done. With an item, shows its steps, the problems that stopped it, the value it returned and where its files are. The exit code is 0, or 2 if there is no such record or item.

```text
✗ otter   rejected   writer left problems after attempt 3 of 3: photos/ is empty

  step            time   attempts   tokens    cost
✗ field_guide    12:40          4   210.0k   $0.88
✓   draft         3:02          1    48.0k   $0.19
✗   photos        9:38          3   162.0k   $0.69

files          runs/june/items/otter/workspace/
last attempt   runs/june/items/otter/calls/0002-writer.work/files/
```

It cuts no path, ID or command, so you can copy them. Without an item, a long value is cut at the end of its line, and a reason after four lines.

A step's figures include the steps inside it, and what earlier runs of the same record spent on it. `files` are those after the last step that finished. For an item that is done, `results` holds only the ones that the pipeline [makes](record.md). When a loop was rejected, `last attempt` holds the files that its checks turned down.

## The display

```text
field_guide   12 items                                   1.2M tokens     14:05     $3.41
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━─────────────────────────────────  7 / 12
✓ 5 done   ✗ 1 rejected   ! 1 failed   ▸ 3 running   · 2 waiting            ↻ 1 retrying

⠹ heron     draft                                        attempt 2/3      4:10     $0.31
  I'll rewrite the opening so that it names the habitat
⠹ kestrel   photos                                       attempt 1/3      2:37     $0.12
  → Bash: ls images/
↻ osprey    revise                                       attempt 1/3      9:42     $0.88
  retry 1: endpoint overloaded

✗ otter     rejected   still too vague after three rounds
! wren      failed     KeyError: 'habitat'
```

It always shows the number of items with each status, and the time, the tokens and the cost of all runs of the record so far. For each running item it shows its innermost step, its attempt, its time and its cost. A cost such as `$0.30+` may be higher, because the cost of a part was not reported, and `$ ?` means that no cost was reported. The [harness](harnesses/README.md) decides whether tokens and cost grow with each request to the model, or come when a turn ends. Below that is what it is doing: the end of what the agent is writing, the last tool it used, how many trials of a `solve` have ended, a problem that the last checks found, or the error being retried. It lists why each item was rejected or failed.

A narrow terminal leaves out the cost of each item. When not everything fits on the screen, the text moves into the item's row, or is left out, and the last lines say how many items are not shown. If some running items are left out, those that may need a look come first and keep their text: the ones being retried, and the [quiet](glossary.md#quiet) ones.

An item is quiet when nothing has happened in it for two minutes. `◷ 2 quiet` counts them, and each says for how long. Its agent may wait for a command that never ends or think for a long time, or a check or a single trial may be slow, so look at what it did last. An item that waits for several trials of a `solve` is not called quiet, because trials take long.

When the run ends or you stop it, a summary stays, with the whole ID of every rejected and failed item.

Control characters in what an agent writes are left out, so it cannot change your terminal.

When the output is not a terminal, `run` prints one plain line for each change of an item's status, step or attempt, for each retry, and each time that more trials of a `solve` have ended. The same summary follows at the end.
